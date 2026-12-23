from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest

from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.safety import ClockEvidence, EvidenceCondition
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.market_data import BestBidOffer
from gridlab.runtime.testnet import (
    BinanceTestnetCredential,
    TestnetGenerationLedger,
    testnet_account_marker_from_rest_snapshot as account_marker,
)
from gridlab.runtime.testnet_campaign_application import (
    CampaignApplication,
    CampaignBlocked,
    _account_authority,
    _account_owner,
    _protect_stage_a_holdings,
    _resolve_manifest,
    _state_from_receipt,
    _verified_fee_policy,
    main,
    run_campaign,
)
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner as CampaignRunner
from gridlab.runtime.testnet_campaign_stop_application import reconcile_stopped_campaign
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignIO
from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi, TestnetRestEvidence as RestEvidence
from gridlab.runtime.testnet_observation import _write_json


from gridlab.runtime.testnet_observation_store import SQLiteTestnetObservationStore
from gridlab.runtime.testnet_profiles import load_testnet_account_manifest
from gridlab.runtime.testnet_report_liveness import verify_testnet_backup_for_restore
from gridlab.runtime.testnet_user_stream import TestnetUserDataFrame as PrivateFrame
from test_ticket164_testnet_transport import execution_report, order_row, response, rest_trade
from test_ticket167_testnet_symbol_decisions import _rules
from test_ticket168_testnet_shared_admission import NOW, _manifest, _open_store, _quote
from test_ticket169_testnet_campaign_runner import _priced_window


def test_campaign_poll_records_market_and_private_durations():
    ticks = iter((0.0, 0.25, 1.75))
    calls = []
    owner = SimpleNamespace(
        monotonic=lambda: next(ticks),
        poll_market=lambda: calls.append("market"),
        poll_private=lambda: calls.append("private"),
    )
    CampaignApplication.poll(owner)
    assert calls == ["market", "private"]
    assert owner._last_market_poll_ms == 250
    assert owner._last_private_poll_ms == 1500


def test_ac_precondition_is_actionable_without_exposing_credentials(tmp_path, monkeypatch, capsys):
    from gridlab.runtime import testnet_campaign_application as app
    from gridlab.runtime import testnet_campaign_venue as venue
    from gridlab.runtime.testnet_observation import ObservationBlocked

    def reject(**kwargs):
        raise ObservationBlocked("Windows AC power is not confirmed")

    monkeypatch.setattr(venue, "compose_testnet_campaign_io", reject)
    monkeypatch.setattr(app.EnvironmentTestnetCredentialProvider, "load", lambda self: SimpleNamespace(
        api_key="fixture-key", api_secret="fixture-secret", credential_version="fixture-generation",
    ))
    example = Path(__file__).resolve().parents[1] / "examples/testnet-multi-grid/supervised/private-eth.json"
    directory = tmp_path / "on-battery"
    assert main(["run", "--stage", "t03", "--manifest", str(example),
                 "--directory", str(directory), "--seconds", "1800", "--source-revision", "1" * 40]) == 1
    output = capsys.readouterr().out
    assert "AC power" in output and "fixture-" not in output
    assert not directory.exists()


def test_timestamp_rejection_is_actionable_and_redacted(tmp_path, monkeypatch, capsys):
    from gridlab.runtime import testnet_campaign_application as app
    from gridlab.runtime import testnet_campaign_venue as venue
    from gridlab.runtime.testnet_private_api import TestnetApiError

    def reject(**kwargs):
        raise TestnetApiError(response(400, {"code": -1021, "msg": "never-print"}))

    monkeypatch.setattr(venue, "compose_testnet_campaign_io", reject)
    monkeypatch.setattr(app.EnvironmentTestnetCredentialProvider, "load", lambda self: SimpleNamespace(
        api_key="fixture-key", api_secret="fixture-secret", credential_version="fixture-generation",
    ))
    example = Path(__file__).resolve().parents[1] / "examples/testnet-multi-grid/supervised/stage-a.json"
    directory = tmp_path / "clock"
    assert main(["run", "--stage", "stage-a", "--manifest", str(example),
                 "--directory", str(directory), "--seconds", "900", "--source-revision", "1" * 40]) == 1
    output = capsys.readouterr().out
    assert "-1021" in output and "synchronization" in output
    assert "never-print" not in output and "fixture-" not in output
    assert not directory.exists()


def test_slow_authenticated_read_services_owner_thread_and_keeps_source_timestamp():
    from threading import Event, get_ident
    from gridlab.runtime.testnet_campaign_application import _ActiveReads

    owner = get_ident()
    release = Event()
    started = Event()
    receipt = _account()
    callbacks = []

    def account():
        assert get_ident() != owner
        started.set()
        assert release.wait(3)
        return receipt

    def service():
        assert get_ident() == owner
        callbacks.append(started.is_set())
        if started.is_set():
            release.set()

    reads = _ActiveReads(SimpleNamespace(account=account), service, lambda: 1.0)
    assert reads.account() is receipt
    assert callbacks[0] is False and callbacks[-2:] == [True, True]
    assert reads.samples[0]["received_at"] == receipt.received_at.identity_payload()


@pytest.mark.parametrize("reason", ["deadline", "account_stop", "grid_stop", "superseded"])
def test_deadline_interrupts_read_without_issuing_another_request(reason):
    from threading import Event
    from gridlab.runtime.testnet_campaign_application import _ActiveReads, _ReadInterrupted

    started, release, finished = Event(), Event(), Event()

    def account():
        started.set()
        try:
            assert release.wait(3)
            return _account()
        finally:
            finished.set()

    def service(*, check_superseded=True):
        if started.is_set() and check_superseded:
            if reason == "superseded":
                release.set()
            raise _ReadInterrupted(reason)

    reads = _ActiveReads(SimpleNamespace(account=account), service, lambda: 1.0)
    try:
        with pytest.raises(_ReadInterrupted, match=reason):
            reads.account()
        assert finished.is_set() == (reason == "superseded")
        assert reads.drained(0) == (reason == "superseded")
        assert reads.attempts[0]["outcome"] == reason
        assert not reads.samples
    finally:
        release.set()
        assert finished.wait(3)
        assert reads.drained(3)


def _account(*, quote="325.25", eth="1.25", locked="0", uid=73):
    payload = {
        "uid": uid, "accountType": "SPOT", "canTrade": True,
        "updateTime": int(NOW.value.timestamp() * 1000),
        "commissionRates": {"maker": "0.001", "taker": "0.001", "buyer": "0", "seller": "0"},
        "balances": [
            {"asset": "USDT", "free": quote, "locked": locked},
            {"asset": "ETH", "free": eth, "locked": "0"},
            {"asset": "BNB", "free": "10", "locked": "0"},
        ],
    }
    return RestEvidence("GET", "/api/v3/account", payload, json.dumps(payload), NOW, 200)


def test_authenticated_opening_custody_is_outside_the_grid_ledger_and_changes_are_visible(tmp_path):
    receipt = _account()
    manifest = _resolve_manifest(_manifest(), receipt)
    assert manifest.total_quote.decimal == _quote("325.25").decimal
    assert manifest.unallocated_quote.decimal == _quote("190.25").decimal
    path = tmp_path / "campaign.sqlite3"
    _open_store(path, manifest)
    runner = CampaignRunner(path, campaign_id="campaign-v1", generation_id="generation-v1")
    observation = _state_from_receipt(receipt, runner)
    runner.settlement.pin_opening_custody(observation)
    runner.settlement.pin_opening_custody(observation)
    pinned = runner.settlement.checkpoint(
        observation=observation, cutoff=NOW, open_orders=(), source_coverage_complete=True,
    )
    assert pinned.ready_for_admission
    assert dict(pinned.unallocated_account_balances)["ETH"].decimal == _quote("1.25").decimal
    assert all("ETH" not in dict(balances) for _, balances in pinned.grid_balances)
    with pytest.raises(ValueError, match="cannot change"):
        runner.settlement.pin_opening_custody(_state_from_receipt(_account(eth="1.24"), runner))
    changed = runner.settlement.checkpoint(
        observation=_state_from_receipt(_account(eth="1.24"), runner),
        cutoff=NOW, open_orders=(), source_coverage_complete=True,
    )
    assert not changed.ready_for_admission
    assert dict(changed.unexplained_native_differences)["ETH"].decimal < 0


@pytest.mark.parametrize("invalid", [None, "NaN", "1e-3", -0.001, "-0.001"])
def test_signed_fee_policy_refuses_incomplete_or_inexact_commission_rates(invalid):
    account = _account()
    account.body["commissionRates"]["buyer"] = invalid
    with pytest.raises(CampaignBlocked, match="signed account commission rates"):
        _verified_fee_policy(account)


def test_private_zero_fee_spacing_preserves_standard_and_fee_bearing_geometry():
    account = _account()
    account.body["commissionRates"].update(maker="0", taker="0", buyer="0", seller="0")
    def widths(private):
        policy = _verified_fee_policy(account, private=private).adaptation_policy
        return (policy.normal_width.decimal, policy.high_volatility_width.decimal)

    assert widths(True) == (Decimal("0.001"), Decimal("0.0015"))
    assert widths(False) == (Decimal("0.025"), Decimal("0.03"))
    account.body["commissionRates"]["seller"] = "0.001"
    assert widths(True) == (Decimal("0.004"), Decimal("0.006"))


def test_opening_requires_signed_spot_identity_unlocked_balances_and_protected_quote():
    manifest = _manifest()
    for receipt, message in (
        (_account(locked="1"), "locked"),
        (_account(quote="149"), "protected holdings"),
    ):
        with pytest.raises(CampaignBlocked, match=message):
            _resolve_manifest(manifest, receipt)
    assert _account_owner(_account(uid=72)) != _account_owner(_account(uid=73))
    with pytest.raises(CampaignBlocked, match="Spot Testnet UID"):
        _account_owner(_account(uid=0))


def test_local_account_authority_prevents_parallel_campaigns_and_requires_closeout(tmp_path):
    owner = _account_owner(_account())
    with _account_authority(owner, "first", root=tmp_path) as marker:
        marker.write_text(json.dumps({"active": True, "campaign_id": "first"}), encoding="utf-8")
        with pytest.raises(CampaignBlocked, match="another local process"):
            with _account_authority(owner, "second", root=tmp_path):
                pytest.fail("two account owners held the same lock")
    with pytest.raises(CampaignBlocked, match="earlier campaign"):
        with _account_authority(owner, "second", root=tmp_path):
            pytest.fail("unresolved state allowed a replacement campaign")
    with pytest.raises(CampaignBlocked, match="clean executable closeout"):
        _protect_stage_a_holdings(_manifest(), marker)
    marker.write_text(json.dumps({
        "active": False, "stage": "stage-a", "qualified": True, "minimum_unallocated_quote": "200",
    }), encoding="utf-8")
    with pytest.raises(CampaignBlocked, match="readiness"):
        _protect_stage_a_holdings(_manifest(), marker)
    marker.write_text(json.dumps({
        "active": False, "stage": "stage-a", "qualified": True, "minimum_unallocated_quote": "200",
        "readiness_passed": True,
    }), encoding="utf-8")
    assert _protect_stage_a_holdings(_manifest(), marker).unallocated_quote.decimal == 200


def test_control_status_retries_transient_atomic_replacement(monkeypatch, tmp_path):
    status = tmp_path / "status.json"
    status.write_text('{"state":"active"}', encoding="utf-8")
    real_replace = Path.replace
    attempts = 0

    def replace_once(source, target):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise PermissionError("recorded Windows sharing error")
        return real_replace(source, target)

    monkeypatch.setattr(Path, "replace", replace_once)
    _write_json(status, {"state": "stopped"})
    assert json.loads(status.read_text(encoding="utf-8"))["state"] == "stopped"
    assert attempts == 2


def test_run_rejects_reuse_of_existing_state_before_reading_credential_bound_io(tmp_path):
    with pytest.raises(CampaignBlocked, match="new state directory"):
        run_campaign(
            stage="stage-a", manifest=replace(_manifest(), environment="testnet"), campaign_id="new",
            directory=tmp_path, seconds=15, source_revision="1" * 40, io=None,
        )


class FixtureVenue:
    """Signed request fixture with one account, real adapters and mutable venue state."""

    def __init__(self, manifest, directory, *, drive_cycle=False, btc_recovery=None):
        self.btc_recovery = btc_recovery
        self.btc_total = Decimal(0)
        self.btc_fee = Decimal(0)
        self.book_consumed = False
        self.delay_overlap = False
        self.directory = directory
        self.seconds = 0.0
        self.credential = BinanceTestnetCredential("fixture-key", "fixture-secret", "fixture-generation")
        self._credential = self.credential
        self._transport = self
        self.clock_discipline = None
        self.base_url = self.credential.rest_base_url
        self.rest = BinanceSpotTestnetRestApi(self, self.credential, clock=self.clock)
        self.generation = TestnetGenerationLedger(self.credential).establish(
            account_marker(_account().body, ()), at=NOW,
        )
        self.orders = {}
        self.trades = []
        self.drive_cycle = drive_cycle
        self.base_total = Decimal("1.25")
        self.quote_total = Decimal("325.25")
        self.placement_params = []
        self.cancel_params = []
        self.native_order_queries = []
        self.private_ready = True
        self.clock_ready = True
        self.grids = {}
        for profile in manifest.grids:
            rules = _rules(profile.symbol, NOW)
            if profile.symbol == "BTCUSDT":
                rules = replace(rules, evidence=replace(
                    rules.evidence, minimum_price=ExactDecimal.parse("0.10", kind="price"),
                ))
            price = Decimal("1550" if profile.symbol == "ETHUSDT" else "51282.05")
            if btc_recovery is not None and profile.symbol == "BTCUSDT":
                price = Decimal("47824.54")
                rules = replace(rules, evidence=replace(
                    rules.evidence, tick_size=ExactDecimal.parse("0.01", kind="price_increment"),
                    step_size=ExactDecimal.parse("0.00001", kind="quantity_increment"),
                    minimum_quantity=ExactDecimal.parse("0.00001", kind="base_quantity"),
                ))
            candles = _priced_window(profile.symbol, price)

            def market(at, profile=profile, rules=rules, price=price, candles=candles):
                if btc_recovery is not None and profile.symbol == "BTCUSDT" and self.trades:
                    if self.seconds < btc_recovery or not self.book_consumed:
                        return SimpleNamespace(candles=candles, rules=rules, best_bid_offer=None,
                                               refusal_reason="quote_unavailable_or_stale")
                    price = Decimal("48000" if getattr(self, "cross_until", 0) > self.seconds else "46629")
                bid = format(price - Decimal(".01"), "f")
                ask = format(price + Decimal(".01"), "f")
                quote = BestBidOffer("market-bbo/v1", "fixture-depth", 1, profile.symbol, at, at, bid, "1", ask, "1")
                return SimpleNamespace(
                    candles=replace(candles, received_at=at), rules=rules,
                    best_bid_offer=quote, refusal_reason=None,
                )

            self.grids[profile.grid_id] = SimpleNamespace(profile=profile, rules=rules, proposal_inputs=market)
        self.account_evidence = self.rest.account()

    def clock(self):
        return DomainTime(NOW.value + timedelta(seconds=self.seconds))

    @property
    def private_observed_at(self):
        return self.clock()

    @property
    def clock_evidence(self):
        now = self.clock()
        return ClockEvidence(
            "clock-evidence/v1", EvidenceCondition.HEALTHY, now, now, now,
            ExactDecimal.parse("0", kind="duration_seconds"), False, "sha256:" + "1" * 64,
        )

    def sleep(self, seconds):
        self.seconds += seconds
        preview = self.directory / "preview.json"
        if preview.is_file() and not (self.directory / "start.json").is_file():
            digest = json.loads(preview.read_text(encoding="utf-8"))["preview_set_digest"]
            assert main(["start", "--directory", str(self.directory),
                         "--preview-digest", digest, "--operator", "recorded-operator"]) == 0

    def poll(self):
        if self.btc_recovery is not None:
            self.book_consumed = self.seconds >= self.btc_recovery

    def drain_market_events(self):
        return ()

    def drain_private(self):
        if self.btc_recovery is not None and self.seconds >= 0.3 and not self.trades and self.orders:
            row = next(row for row in self.orders.values() if row["symbol"] == "BTCUSDT")
            frame = self.fill(row)
            return frame, frame
        if self.drive_cycle and self.seconds >= 0.3:
            orders = [row for row in self.orders.values() if row["symbol"] == "ETHUSDT"]
            if orders and self.seconds < 2:
                row = orders[-1]
                if row["status"] in {"NEW", "PARTIALLY_FILLED"} and (len(orders) == 1 or row["side"] == "SELL"):
                    frame = self.fill(row)
                    return frame, frame
        return ()

    def fill(self, row):
        original = Decimal(row["origQty"])
        previous = Decimal(row["executedQty"])
        quantity = original if self.btc_recovery is not None else (
            Decimal("0.003") if previous == 0 else original - previous
        )
        cumulative = previous + quantity
        price = Decimal(row["price"])
        quote_quantity = price * quantity
        cumulative_quote = price * cumulative
        fee = Decimal(0) if self.btc_recovery is not None else Decimal("0.001")
        sign = Decimal(1) if row["side"] == "BUY" else Decimal(-1)
        if self.btc_recovery is not None:
            self.btc_total += sign * quantity - self.btc_fee
        else:
            self.base_total += sign * quantity
        self.quote_total -= sign * quote_quantity + fee
        trade_id = len(self.trades) + (775288 if self.btc_recovery is not None else 1)
        stamp = int(self.clock().value.timestamp() * 1000)
        state = "FILLED" if cumulative == original else "PARTIALLY_FILLED"
        self.orders[row["clientOrderId"]] = {
            **row, "status": state, "executedQty": format(cumulative, "f"),
            "cummulativeQuoteQty": format(cumulative_quote, "f"), "updateTime": stamp,
        }
        fee_asset = "BTC" if self.btc_recovery is not None else "USDT"
        fee += self.btc_fee
        self.trades.append(rest_trade(
            id=trade_id, symbol=row["symbol"], orderId=row["orderId"], time=stamp,
            price=row["price"], qty=format(quantity, "f"), quoteQty=format(quote_quantity, "f"),
            commission=format(fee, "f"), commissionAsset=fee_asset, isBuyer=row["side"] == "BUY",
        ))
        event = execution_report(
            E=stamp, T=stamp, s=row["symbol"], c=row["clientOrderId"], S=row["side"],
            X=state, i=row["orderId"], t=trade_id, I=8000 + trade_id, q=row["origQty"], p=row["price"],
            l=format(quantity, "f"), z=format(cumulative, "f"), L=row["price"], n=format(fee, "f"),
            N=fee_asset, Z=format(cumulative_quote, "f"), Y=format(quote_quantity, "f"),
        )
        message = {"event": event}
        return PrivateFrame(json.dumps(message), message, event, 1, self.clock())

    make_routes = TestnetCampaignIO.make_routes

    def request(self, method, path, *, query="", api_key=None, **_):
        params = {name: values[0] for name, values in parse_qs(query).items()}
        unsigned = query.rsplit("&signature=", 1)[0].encode("ascii")
        expected = hmac.new(b"fixture-secret", unsigned, hashlib.sha256).hexdigest()
        assert api_key == "fixture-key" and params["timestamp"] and hmac.compare_digest(params["signature"], expected)
        stamp = int(self.clock().value.timestamp() * 1000)
        if path == "/api/v3/account":
            if self.trades and self.btc_recovery is not None:
                # A book update arrives during synchronous account I/O.
                self.book_consumed = False
            locked = sum(
                ((Decimal(row["origQty"]) - Decimal(row["executedQty"])) * Decimal(row["price"])
                 for row in self.orders.values() if row["status"] in {"NEW", "PARTIALLY_FILLED"}
                 and row["side"] == "BUY"), Decimal(0),
            )
            account = _account(quote=format(self.quote_total - locked, "f"), locked=format(locked, "f"),
                               eth=format(self.base_total, "f")).body
            account["updateTime"] = stamp
            if self.btc_recovery is not None:
                account["commissionRates"].update(maker="0", taker="0")
                held = sum((Decimal(row["origQty"]) for row in self.orders.values()
                            if row["side"] == "SELL" and row["status"] == "NEW"), Decimal(0))
                account["balances"].append({"asset": "BTC", "free": str(self.btc_total - held),
                                            "locked": str(held)})
            return response(200, account)
        if path == "/api/v3/openOrders":
            return response(200, [row for row in self.orders.values() if row["status"] in {"NEW", "PARTIALLY_FILLED"}
                                  and params.get("symbol", row["symbol"]) == row["symbol"]])
        if path == "/api/v3/myTrades":
            if self.delay_overlap and self.trades:
                self.seconds += 0.55
            return response(200, [trade for trade in self.trades if trade["symbol"] == params["symbol"]
                                  and ("orderId" not in params or trade["orderId"] == int(params["orderId"]))
                                  and trade["id"] >= int(params.get("fromId", "0"))])
        assert path == "/api/v3/order"
        if method == "POST":
            if self.btc_recovery is not None and params["side"] == "SELL":
                self.seconds += .02
                if getattr(self, "reject_maker", False):
                    self.placement_params.append(params)
                    return response(400, {"code": -2010, "msg": "Order would immediately match and take."})
            self.placement_params.append(params)
            client_id = params["newClientOrderId"]
            row = order_row(
                symbol=params["symbol"], clientOrderId=client_id, orderId=len(self.placement_params) + 100,
                price=params["price"], origQty=params["quantity"], updateTime=stamp, time=stamp,
                side=params["side"],
            )
            if self.btc_recovery is not None and params["symbol"] == "BTCUSDT":
                if params["side"] == "BUY":
                    if not self.trades:
                        row["orderId"] = 3492984
                else:
                    assert self.seconds >= self.btc_recovery
            self.orders[client_id] = row
            return response(200, row)
        if method == "DELETE":
            client_id = params["origClientOrderId"]
            row = self.orders[client_id]
            self.cancel_params.append(params)
            row = {**row, "clientOrderId": f"cancel-{row['orderId']}", "status": "CANCELED", "updateTime": stamp}
            self.orders[client_id] = row
            return response(200, {**row, "origClientOrderId": client_id, "transactTime": stamp})
        if "orderId" in params:
            self.native_order_queries.append((params["symbol"], int(params["orderId"])))
            row = next((item for item in self.orders.values()
                        if item["symbol"] == params["symbol"] and item["orderId"] == int(params["orderId"])), None)
        else:
            row = self.orders.get(params["origClientOrderId"])
            if row is not None and row["clientOrderId"] != params["origClientOrderId"]:
                row = None  # The matching engine freed the canceled order's original client ID.
        if row is None:
            return response(400, {"code": -2013, "msg": "Order does not exist."})
        return response(200, row)


def _btc_recovery_manifest():
    template = _manifest(shared_cap="60")
    return replace(template, unallocated_quote=_quote("25"), grids=tuple(
        replace(grid, level_count_including_bounds=4 if grid.symbol == "BTCUSDT" else 2,
                allocated_quote=_quote("65" if grid.symbol == "BTCUSDT" else "60"),
                principal_quote=_quote("15"), local_max_open_buy_notional=_quote("30"),
                fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))


def test_multiple_btc_fills_reconcile_between_paired_sell_admissions(tmp_path):
    from gridlab.canonical.configuration import Spacing

    class TwoFillVenue(FixtureVenue):
        def request(self, method, path, *, query="", **kwargs):
            params = parse_qs(query)
            additional_buy = (
                method == "POST"
                and path == "/api/v3/order"
                and params.get("symbol") == ["BTCUSDT"]
                and params.get("side") == ["BUY"]
                and any(row["symbol"] == "BTCUSDT" for row in self.orders.values())
            )
            if not additional_buy:
                return super().request(method, path, query=query, **kwargs)
            recovery = self.btc_recovery
            self.btc_recovery = None
            try:
                return super().request(method, path, query=query, **kwargs)
            finally:
                self.btc_recovery = recovery

        def drain_private(self):
            if self.seconds >= 0.3 and not self.trades:
                orders = [row for row in self.orders.values()
                          if row["symbol"] == "BTCUSDT" and row["side"] == "BUY"]
                if len(orders) >= 2:
                    return tuple(self.fill(row) for row in orders[:2])
            return ()

    template = _btc_recovery_manifest()
    manifest = replace(template, total_quote=_quote("235"), grids=tuple(
        replace(grid, allocated_quote=_quote("150"), level_count_including_bounds=9,
                spacing=Spacing.ARITHMETIC)
        if grid.symbol == "BTCUSDT" else grid
        for grid in template.grids
    ))
    directory = tmp_path / "multiple-fills"
    io = TwoFillVenue(manifest, directory, btc_recovery=0)
    run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="multiple-fills", directory=directory,
        seconds=8, source_revision="1" * 40, io=io, power_guard=nullcontext(),
        lock_root=tmp_path / "authority",
        application_factory=lambda *args: CampaignApplication(
            *args, monotonic=lambda: io.seconds, sleep=io.sleep
        ),
    )
    status = json.loads((directory / "status.json").read_text())
    assert status["reason"] == "deadline", status
    assert len(io.trades) == 2
    assert len([row for row in io.placement_params if row["side"] == "SELL"]) == 2


@pytest.mark.parametrize("reject", [False, True])
def test_paired_maker_pre_send_change_or_transport_rejection(tmp_path, reject):
    manifest = _btc_recovery_manifest()
    directory = tmp_path / "campaign"
    io = FixtureVenue(manifest, directory, btc_recovery=0)
    io.reject_maker = reject
    io.delay_overlap = True
    io.btc_fee = Decimal(0)

    class ChangedBook(CampaignApplication):
        def placement_guard(self, grid_id, command, at):
            if command.side == "SELL" and not reject:
                io.cross_until = io.seconds + 1
            super().placement_guard(grid_id, command, at)

    run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="maker", directory=directory,
        seconds=4, source_revision="1" * 40, io=io, power_guard=nullcontext(),
        lock_root=tmp_path / "authority",
        application_factory=lambda *args: ChangedBook(*args, monotonic=lambda: io.seconds, sleep=io.sleep),
    )
    status = json.loads((directory / "status.json").read_text())
    [reaction] = status["fill_reactions"].values()
    assert reaction["state"] == ("REJECTED" if reject else "STOPPED")
    assert Decimal(reaction["price"]) == Decimal("47412.76")
    if not reject:
        assert reaction["reason"] == "proposed maker order crosses the current verified book"
    sells = [row for row in io.placement_params if row["side"] == "SELL"]
    assert len(sells) == int(reject)
    assert all(row["type"] == "LIMIT_MAKER" for row in sells)
    assert io.btc_total == Decimal("0.00032")
    assert status["order_authority"] is False


@pytest.mark.parametrize("recover_at,fee,hold", [
    (1.6, "0", "quote_unavailable_or_stale"), (60, "0", "quote_unavailable_or_stale"),
    (1.6, "0.00000032", "quote_unavailable_or_stale"),
    (0, "0", "maker_would_cross"), (0, "0", "shared_open_buy_cap_exceeded"),
])
def test_stage_b_duplicate_btc_fill_waits_for_current_book_or_stop(tmp_path, monkeypatch, recover_at, fee, hold):
    manifest = _btc_recovery_manifest()
    directory = tmp_path / "campaign"
    io = FixtureVenue(manifest, directory, btc_recovery=recover_at)
    io.delay_overlap = True
    io.btc_fee = Decimal(fee)
    if hold == "maker_would_cross":
        io.cross_until = 2
    if hold == "shared_open_buy_cap_exceeded":
        original = CampaignRunner.dispatch_fill_reaction
        def refuse_once(runner, *args, **kwargs):
            monkeypatch.setattr(CampaignRunner, "dispatch_fill_reaction", original)
            return SimpleNamespace(admission=SimpleNamespace(admitted=False, command=None, reason=hold),
                                   refusal_reason=None, dispatch=None)
        monkeypatch.setattr(CampaignRunner, "dispatch_fill_reaction", refuse_once)
    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="btc-recovery", directory=directory,
        seconds=4, source_revision="1" * 40, io=io, power_guard=nullcontext(),
        lock_root=tmp_path / "authority",
        application_factory=lambda *args: CampaignApplication(*args, monotonic=lambda: io.seconds, sleep=io.sleep),
    )
    [trade] = io.trades
    assert (trade["orderId"], trade["id"]) == (3492984, 775288)
    assert Decimal(trade["price"]) == Decimal("46628.92")
    assert Decimal(trade["qty"]) == Decimal("0.00032")
    assert Decimal(trade["quoteQty"]) == Decimal("14.92125440")
    terminal = json.loads((directory / "financial-terminal.json").read_text())
    btc = next(grid for grid in terminal["grids"] if grid["symbol"] == "BTCUSDT")
    assert Decimal(btc["balances"]["BTC"]) == Decimal("0.00032") - Decimal(fee)
    assert btc["balances"]["USDT"] == "50.0787456"
    assert len(btc["fills"]) == 1 and not btc["completed_cycles"]
    sells = [order for order in io.placement_params if order["side"] == "SELL"]
    assert len(sells) == int(recover_at < 4)
    if sells:
        assert Decimal(sells[0]["quantity"]) == Decimal("0.00031" if io.btc_fee else "0.00032")
    events = [json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()]
    assert any(event.get("shared_hold") == "account_overlap_in_progress" for event in events)
    if recover_at:
        assert any(event.get("grid_holds", {}).get("BTCUSDT") == ["quote_unavailable_or_stale"]
                   and event["grid_holds"]["ETHUSDT"] == [] for event in events)
    [sell] = [row for row in btc["orders"] if row["side"] == "SELL"]
    assert sell["execution_state"] == ("CANCELLED" if sells else "INTERNAL_OBLIGATION")
    status = json.loads((directory / "status.json").read_text())
    [reaction] = status["fill_reactions"].values()
    from gridlab.canonical._identity import content_identity
    from gridlab.runtime.testnet_report_spool import TestnetReportReader

    assert terminal["fill_reactions"] == status["fill_reactions"]
    body = dict(terminal)
    checkpoint_id = body.pop("source_checkpoint_id")
    assert content_identity("testnet-offline-source-checkpoint/v1", body) == checkpoint_id
    reader = TestnetReportReader(
        directory / "reports", tmp_path / "report-reader",
        account_id=terminal["account_id"], account_scope_id=terminal["account_scope_id"],
    )
    assert reader.scan(observed_at=io.clock()).accepted == (terminal,)
    assert reaction["last_deferral"] == hold
    assert reaction["settlement_source"] == "private_stream"
    assert reaction["dequeued_at"] <= reaction["settlement_observed_at"] <= reaction["scheduled_at"]
    assert reaction["receipt_to_dequeue_ms"] >= 0
    assert reaction["scheduled_at"] <= reaction["decision_at"]
    assert reaction["wire_sent_at"] is None and reaction["sqlite_commit_at"] is None
    assert reaction["state"] == ("ACKNOWLEDGED" if sells else "STOPPED")
    assert status["readiness_passed"] is False
    with _account_authority(_account_owner(io.account_evidence), "next", root=tmp_path / "authority") as marker:
        assert json.loads(marker.read_text())["qualified"] is False
    if sells:
        assert reaction["claim_to_result_ms"] >= 20
        assert reaction["decision_at"] <= reaction["claimed_at"] <= reaction["result_at"]
    obligation = sell["paired_obligation"]
    assert Decimal(obligation["acquired_base"]) == Decimal("0.00032")
    assert Decimal(obligation["intended_price"]) > 0
    assert obligation["age_seconds"] > 0
    [lot] = btc["inventory_lots"]
    assert lot["lot_id"] == obligation["lot_id"]
    assert lot["paired_order_state"] == ("CANCELLED" if sells else "ACTIVE")
    assert lot["stop_latched"] is True
    assert Decimal(lot["inventory"]) + Decimal(lot["retained"]) == Decimal("0.00032") - Decimal(fee)
    assert lot["last_deferral"] == hold
    assert not btc["history_limits"]["inventory_lots_truncated"]


@pytest.mark.parametrize(
    "drive_cycle,monitor_failure,stop_display_failures",
    [
        (False, False, ()),
        (True, False, ()),
        (False, True, ()),
        (False, False, (sqlite3.OperationalError,)),
        (False, False, (ValueError,)),
        (False, False, (ValueError, ValueError)),
    ],
)
def test_executable_host_uses_exact_signed_maker_orders_and_automatic_stop(
    tmp_path, drive_cycle, monitor_failure, stop_display_failures, monkeypatch,
):
    if monitor_failure:
        from gridlab.runtime.testnet_observation_monitor import TestnetObservationMonitor

        def fail_terminal_write(self, reason):
            raise OSError("fixture disk unavailable")

        monkeypatch.setattr(TestnetObservationMonitor, "finish", fail_terminal_write)
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2, principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "campaign"
    io = FixtureVenue(manifest, directory, drive_cycle=drive_cycle)
    failures: list[Exception] = []
    display_failures = []

    class ObservedApplication(CampaignApplication):
        def run_active(self, plan, authorization, routes):
            try:
                return super().run_active(plan, authorization, routes)
            except Exception as exc:
                failures.append(exc)
                raise

        def closeout(self, routes, reason):
            display_failures.extend(stop_display_failures)
            return super().closeout(routes, reason)

        def durable_orders(self):
            if display_failures:
                assert self.runner.admission.stop_for_grid(self.runner.manifest.grids[0].grid_id)
                failure = display_failures.pop(0)
                raise failure("fixture STOPPING display failure")
            return super().durable_orders()

    def application(*args):
        return ObservedApplication(*args, monotonic=lambda: io.seconds, sleep=io.sleep)

    result = run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="recorded-host", directory=directory,
        seconds=4, source_revision="1" * 40, io=io, power_guard=nullcontext(),
        lock_root=tmp_path / "authority", application_factory=application,
    )
    status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
    if failures:
        raise failures[0]
    assert result, status
    assert {order["symbol"] for order in io.placement_params} == {"ETHUSDT", "BTCUSDT"}
    assert all(order["type"] == "LIMIT_MAKER" for order in io.placement_params)
    eth_sides = [order["side"] for order in io.placement_params if order["symbol"] == "ETHUSDT"]
    assert eth_sides == (["BUY", "SELL", "BUY"] if drive_cycle else ["BUY"])
    assert {order["origClientOrderId"] for order in io.cancel_params} == {
        key for key, row in io.orders.items() if row["status"] != "FILLED"
    }
    assert set(io.native_order_queries) == {
        (row["symbol"], row["orderId"]) for row in io.orders.values() if row["status"] == "CANCELED"
    }
    assert status["state"] == "STOPPED" and status["reconciled"] is True
    if monitor_failure:
        assert status["readiness_passed"] is False
        assert status["monitor_finish_failure"] == "OSError"
    if stop_display_failures:
        assert not display_failures
        assert status["stop_publication_failed"] is True
        assert status["readiness_passed"] is False
        assert len(io.cancel_params) == 2
    assert status["reason"] == "deadline" and status["order_authority"] is False
    if len(stop_display_failures) > 1:
        assert "orders" not in status and "telemetry" not in status
    else:
        assert status["orders"] and all(item["venue_order_id"] for item in status["orders"])
    assert (directory / "financial-terminal.json").is_file()
    assert len(list((directory / "backups").glob("*.sqlite3.gz"))) == 1
    if drive_cycle:
        assert len(io.trades) == 4
        terminal = json.loads((directory / "financial-terminal.json").read_text(encoding="utf-8"))
        assert not terminal["unexplained_native_differences"]
        eth = next(grid for grid in terminal["grids"] if grid["symbol"] == "ETHUSDT")
        assert len(eth["completed_cycles"]) == 1
        assert sum(order["execution_state"] == "FILLED" and order["side"] == "SELL"
                   for order in eth["orders"]) == 1
        [backup_manifest] = (directory / "backups").glob("*.json")
        original = CampaignRunner(directory / "campaign.sqlite3", campaign_id="recorded-host",
                                  generation_id=io.generation.generation_id)
        identity = {"account_scope_id": original.account_scope_id, "generation_id": original.generation_id}
        restored_database = tmp_path / "restored.sqlite3"
        verify_testnet_backup_for_restore(
            backup_manifest, expected_account_scope_id=original.account_scope_id,
            expected_campaign_id=original.campaign_id, expected_generation_id=original.generation_id,
            expected_manifest_id=original.manifest.manifest_id, restore_to=restored_database,
        )
        restored = CampaignRunner(restored_database, campaign_id=original.campaign_id,
                                  generation_id=original.generation_id)
        source_observations = SQLiteTestnetObservationStore(directory / "campaign.sqlite3", **identity)
        restored_observations = SQLiteTestnetObservationStore(restored_database, **identity)
        assert source_observations.stats().distinct_balance_body_count > 1
        assert restored_observations.read_balance_snapshots() == source_observations.read_balance_snapshots()
        for grid in original.manifest.grids:
            key = original.campaign_id, original.generation_id, grid.grid_id
            assert restored.admission.allocation_projection(*key) == original.admission.allocation_projection(*key)


def test_start_readiness_recovers_after_operator_window_without_shortening_requested_duration(tmp_path):
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2, principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "delayed-start"
    io = FixtureVenue(manifest, directory)
    # Preview sees healthy evidence. After the valid digest-bound START arrives,
    # hold ETH for 25 simulated seconds, beyond the operator receipt window.
    eth = next(grid for grid in io.grids.values() if grid.profile.symbol == "ETHUSDT")
    ready_inputs = eth.proposal_inputs

    def delayed_inputs(at):
        market = ready_inputs(at)
        if (directory / "start.json").is_file() and io.seconds < 25:
            return SimpleNamespace(**{**vars(market), "refusal_reason": "quote_unavailable_or_stale"})
        return market

    eth.proposal_inputs = delayed_inputs
    observed = {}

    class NoWaitApplication(CampaignApplication):
        def run_active(self, plan, authorization, routes):
            observed["authorization"] = authorization
            observed["routes"] = routes
            return "deadline"

        def closeout(self, routes, reason):
            assert reason == "deadline"
            return True

    def application(*args):
        return NoWaitApplication(*args, monotonic=lambda: io.seconds, sleep=io.sleep)

    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="delayed-start", directory=directory,
        seconds=600, source_revision="1" * 40, io=io, power_guard=nullcontext(),
        lock_root=tmp_path / "authority", application_factory=application,
    )
    authorization = observed["authorization"]
    assert authorization.confirmed_at.value >= NOW.value + timedelta(seconds=25)
    assert (authorization.expires_at.value - authorization.confirmed_at.value).total_seconds() == 600
    assert {route.grid_id for route in observed["routes"]} == {grid.grid_id for grid in manifest.grids}
    assert not io.placement_params
    assert (directory / "authorization.json").is_file()


def test_start_readiness_timeout_refuses_all_symbols_without_authority(tmp_path):
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2, principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "never-ready"
    io = FixtureVenue(manifest, directory)
    for grid in io.grids.values():
        ready_inputs = grid.proposal_inputs

        def unavailable(at, ready_inputs=ready_inputs, grid=grid):
            market = ready_inputs(at)
            if (directory / "start.json").is_file():
                return SimpleNamespace(**{**vars(market), "refusal_reason": "quote_unavailable_or_stale"})
            return market

        grid.proposal_inputs = unavailable

    def application(*args):
        return CampaignApplication(*args, monotonic=lambda: io.seconds, sleep=io.sleep)

    with pytest.raises(CampaignBlocked, match="current authenticated account and market evidence"):
        run_campaign(
            stage="stage-a", manifest=manifest, campaign_id="never-ready", directory=directory,
            seconds=600, source_revision="1" * 40, io=io, power_guard=nullcontext(),
            lock_root=tmp_path / "authority", application_factory=application,
        )
    assert not (directory / "authorization.json").exists()
    assert not io.placement_params
    events = [json.loads(line) for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    timeout = next(event for event in events if event["type"] == "start_readiness_timeout")
    assert set(timeout["hold_samples"]) == {"ETHUSDT:quote_unavailable_or_stale", "BTCUSDT:quote_unavailable_or_stale"}


def test_confirmed_start_refuses_noncanonical_rule_provenance_before_dispatch(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples/testnet-multi-grid/supervised/stage-a.json"
    manifest = load_testnet_account_manifest(example, executable_campaign=True)
    directory = tmp_path / "invalid-rule-provenance"
    io = FixtureVenue(manifest, directory)
    btc = next(grid for grid in io.grids.values() if grid.profile.symbol == "BTCUSDT")
    original_market = btc.proposal_inputs
    original_rules = btc.rules
    btc.rules = replace(original_rules, evidence=replace(
        original_rules.evidence, source=EventSource("binance-testnet", "campaign-exchangeInfo:BTCUSDT"),
    ))

    def market(at):
        original = original_market(at)
        return SimpleNamespace(**{**vars(original), "rules": btc.rules})

    btc.proposal_inputs = market

    def application(*args):
        return CampaignApplication(*args, monotonic=lambda: io.seconds, sleep=io.sleep)

    with pytest.raises(CampaignBlocked, match="BTCUSDT START safety evidence rejected.*exchangeInfo provenance"):
        run_campaign(
            stage="stage-a", manifest=manifest, campaign_id="wrong-exchange-info", directory=directory,
            seconds=600, source_revision="1" * 40, io=io, power_guard=nullcontext(),
            lock_root=tmp_path / "authority", application_factory=application,
        )
    assert (directory / "preview.json").is_file() and (directory / "start.json").is_file()
    assert not (directory / "authorization.json").exists()
    assert not io.placement_params


def test_routes_refuse_a_manifest_allocation_label_in_place_of_the_canonical_id(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples/testnet-multi-grid/supervised/stage-a.json"
    manifest = load_testnet_account_manifest(example, executable_campaign=True)
    directory = tmp_path / "wrong-allocation-identity"
    io = FixtureVenue(manifest, directory)
    build_routes = io.make_routes

    def try_label(preview_set, authorization):
        first, *others = preview_set.grids
        label = io.grids[first.grid_id].profile.allocation_id
        assert label != first.allocation_id == first.preview.allocation_id
        altered = replace(preview_set, grids=(replace(first, allocation_id=label), *others))
        return build_routes(altered, authorization)

    io.make_routes = try_label

    def application(*args):
        return CampaignApplication(*args, monotonic=lambda: io.seconds, sleep=io.sleep)

    with pytest.raises(ValueError, match="current venue or market identity"):
        run_campaign(
            stage="stage-a", manifest=manifest, campaign_id="wrong-allocation-id", directory=directory,
            seconds=600, source_revision="1" * 40, io=io, power_guard=nullcontext(),
            lock_root=tmp_path / "authority", application_factory=application,
        )
    assert (directory / "start.json").is_file() and not (directory / "authorization.json").exists()
    assert not io.placement_params


@pytest.mark.parametrize("original_btc_levels", [False, True])
def test_stage_a_example_profiles_validate_the_full_canonical_capital_envelope(tmp_path, original_btc_levels):
    example = Path(__file__).resolve().parents[1] / "examples/testnet-multi-grid/supervised/stage-a.json"
    manifest = load_testnet_account_manifest(example, executable_campaign=True)
    if original_btc_levels:
        manifest = replace(manifest, grids=tuple(
            replace(grid, level_count_including_bounds=5) if grid.symbol == "BTCUSDT" else grid
            for grid in manifest.grids
        ))
    directory = tmp_path / "campaign"
    io = FixtureVenue(manifest, directory)

    def application(*args):
        return CampaignApplication(*args, monotonic=lambda: io.seconds, sleep=io.sleep)

    args = dict(stage="stage-a", manifest=manifest, campaign_id="example-host", directory=directory,
                seconds=2, source_revision="1" * 40, io=io, power_guard=nullcontext(),
                lock_root=tmp_path / "authority", application_factory=application)
    if original_btc_levels:
        with pytest.raises(CampaignBlocked, match="BTCUSDT.*planned_obligations_exceed_capital_envelope"):
            run_campaign(**args)
        assert not io.placement_params
        assert not (directory / "authorization.json").exists()
    else:
        assert run_campaign(**args)
        assert {order["symbol"] for order in io.placement_params} == {"BTCUSDT", "ETHUSDT"}


def test_restart_reconciles_owned_orders_without_resuming_or_changing_deadline(tmp_path):
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2, principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "interrupted"
    io = FixtureVenue(manifest, directory)

    class InterruptedApplication(CampaignApplication):
        def _run_until_deadline(self, *args):
            reason = super()._run_until_deadline(*args)
            # The scripted clock reaches the deadline without waiting for the
            # real display writer. Drain it before injecting owner process loss.
            if self._display.pending is not None:
                self._display.pending.result(timeout=5)
            return reason

        def closeout(self, routes, reason):
            assert reason == "deadline", self.status.get("failure_sites")
            raise OSError("recorded process loss before closeout")

    def application(*args):
        return InterruptedApplication(*args, monotonic=lambda: io.seconds, sleep=io.sleep)

    lock_root = tmp_path / "authority"
    with pytest.raises(OSError, match="recorded process loss"):
        run_campaign(
            stage="stage-a", manifest=manifest, campaign_id="interrupted-host", directory=directory,
            seconds=4, source_revision="1" * 40, io=io, power_guard=nullcontext(), lock_root=lock_root,
            application_factory=application,
        )
    saved_authorization = (directory / "authorization.json").read_bytes()
    before = len(io.placement_params)
    original_generation = io.generation
    io.account_evidence = io.rest.account()
    io.generation = TestnetGenerationLedger(io.credential).establish(
        account_marker(io.account_evidence.body, ()), at=io.clock(),
    )
    assert io.generation.generation_id != original_generation.generation_id
    assert reconcile_stopped_campaign(directory, io, lock_root=lock_root)
    assert len(io.placement_params) == before == 2
    assert len(io.cancel_params) == 2
    assert (directory / "authorization.json").read_bytes() == saved_authorization
