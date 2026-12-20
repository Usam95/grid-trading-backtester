"""Use real stopped SQLite custody and synthetic, local REST receipts."""

from dataclasses import replace
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import testnet_exit_review as review
from gridlab.runtime import testnet_exit_supervisor as supervisor
from test_testnet_adaptive_application import _exercise
from test_testnet_stopped_exit import _Released
from test_ticket167_testnet_symbol_decisions import _rules


def test_preview_isolated_until_fresh_confirmation(tmp_path, monkeypatch):
    _, source, venue, _ = _exercise(tmp_path, _Released, "1550")
    lot = supervisor.stopped_exit(source)
    terminal = json.loads((source / "financial-terminal.json").read_bytes())
    at = DomainTime(datetime.fromisoformat(terminal["cutoff"]) + timedelta(seconds=10))
    rules = _rules(lot.symbol, at)
    root = tmp_path / "authority"
    root.mkdir()
    marker = root / (lot.account_owner + ".json")
    marker.write_text(
        json.dumps(
            dict(
                active=False,
                campaign_id=lot.campaign_id,
                qualified=True,
                readiness_passed=True,
                stage="t07auto4",
                evidence_directory=str(source.resolve()),
            )
        ),
        encoding="utf-8",
    )
    original = marker.read_bytes()
    db = supervisor.journal_path(marker, None, lot)
    assert db != supervisor.journal_path(marker, None, replace(lot, campaign_id="other"))
    assert marker.with_suffix(".restoration.sqlite3") == supervisor.journal_path(
        marker, None, replace(lot, campaign_id="9c49bd22f3634bbc9317245613705611")
    )
    account = dict(venue.account_evidence.body)
    account["balances"] = [
        dict(asset=k, free=v, locked="0") for k, v in terminal["observed_account_balances"].items()
    ]
    account["commissionRates"] = dict.fromkeys(("maker", "taker", "buyer", "seller"), "0")
    order = dict(
        symbol=lot.symbol,
        side="SELL",
        status="CANCELED",
        type="LIMIT_MAKER",
        orderId=lot.sell_venue_order_id,
        price=str(lot.target),
        clientOrderId=venue.placement_params[-1]["newClientOrderId"],
        origQty=str(lot.pair.paired_base_quantity),
        executedQty="0",
        cummulativeQuoteQty="0",
    )
    bid = str(lot.target - Decimal("0.01"))
    quote = dict(symbol=lot.symbol, bidPrice=bid, askPrice=str(lot.target))

    def receipt(endpoint, body):
        return SimpleNamespace(
            method="GET",
            status_code=200,
            path="/api/v3/" + endpoint,
            body=body,
            raw_payload=json.dumps(body),
            received_at=at,
        )

    rest = SimpleNamespace(
        exchange_info=lambda **kw: receipt("exchangeInfo", {}),
        query_order=lambda **kw: receipt("order", order),
        my_trades=lambda **kw: receipt("myTrades", []),
        account=lambda: receipt("account", account),
        open_orders=lambda: receipt("openOrders", []),
        book_ticker=lambda **kw: receipt("ticker/bookTicker", quote),
    )
    manifest = supervisor.TestnetAccountManifest.from_payload(
        json.loads((source / "opening.json").read_bytes())["manifest"]
    )
    (profile,) = manifest.grids
    market = SimpleNamespace(
        candles=(),
        best_bid_offer=SimpleNamespace(bid_price=bid),
        refusal_reason=None,
    )
    grid = SimpleNamespace(profile=profile, proposal_inputs=lambda now: market)
    io = SimpleNamespace(
        generation=SimpleNamespace(generation_id="sha256:" + "a" * 64, reset_detected=False),
        grids={lot.grid_id: grid},
        clock_ready=True,
        private_ready=True,
        rest=rest,
        poll=lambda: None,
        drain_private=lambda: (),
        clock=lambda: at,
        account_evidence=rest.account(),
        make_routes=lambda *args, **kw: (
            SimpleNamespace(venue_rules=rules.evidence, adapter=None),
        ),
    )
    monkeypatch.setattr(supervisor, "review", lambda *args: ())
    monkeypatch.setattr(
        supervisor, "_observe_opening", lambda *a: (rest.account(), {lot.symbol: 1})
    )
    monkeypatch.setattr(review, "venue_rules_from_exchange_info", lambda *a, **kw: rules.evidence)
    dispatched = []
    monkeypatch.setattr(supervisor, "dispatch_restored_exit", lambda **kw: dispatched.append(kw))

    def run(confirm):
        return supervisor.supervise_exit(
            source=source,
            owner_root=root,
            campaign_id="successor",
            io=io,
            stop_requested=lambda: False,
            confirm=confirm,
        )

    def approve(plan):
        return "fixture", plan.preview_set_digest

    assert run(lambda plan: None) is None
    assert not db.exists() and marker.read_bytes() == original
    io.generation.generation_id = "sha256:" + "b" * 64

    def expired(plan):
        io.clock = lambda: DomainTime(at.value + timedelta(seconds=6))
        return approve(plan)

    with pytest.raises((ValueError, supervisor.CampaignBlocked)):
        run(expired)
    io.clock = lambda: at
    assert not db.exists()

    def changed(plan):
        marker.write_bytes(original + b" ")
        return approve(plan)

    with pytest.raises(supervisor.CampaignBlocked):
        run(changed)
    marker.write_bytes(original)
    assert not db.exists() and not dispatched

    # Refusal while committing the reservation must also roll back its receipts.
    polls = 0

    def interrupt():
        nonlocal polls
        polls += 1
        return ("late-fill",) if polls == 3 else ()

    io.drain_private = interrupt
    with pytest.raises(supervisor.CampaignBlocked, match="private events"):
        run(approve)
    assert db.is_file() and not dispatched
    with closing(sqlite3.connect(db)) as con:
        assert not con.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('testnet_restored_exits','testnet_exit_review_receipts')"
        ).fetchall()
    io.drain_private = lambda: ()
    run(approve)
    (sent,) = dispatched
    with closing(sqlite3.connect(db)) as con:
        ((key, auth, data),) = con.execute(
            "SELECT command, authorization, receipts FROM testnet_exit_review_receipts"
        )
        assert con.execute("SELECT COUNT(*) FROM testnet_restored_exits").fetchone() == (1,)
    assert key == sent["restored"].command.command_id
    assert auth == sent["authorization"].authorization_id
    receipts = json.loads(data)
    assert len(receipts) == 6
    assert [r["path"] for r in receipts if r["signed"]] == [
        "/api/v3/order",
        "/api/v3/myTrades",
        "/api/v3/account",
        "/api/v3/openOrders",
    ]
    assert receipts[3]["sha256"] == hashlib.sha256(json.dumps(account).encode()).hexdigest()
    assert "balances" not in data and marker.read_bytes() == original
    with closing(sqlite3.connect(db)) as con:
        rows = con.execute("SELECT digest,payload FROM testnet_exit_response_bodies").fetchall()
        assert {k for k, _ in rows} == {r["sha256"] for r in receipts}
        assert all(hashlib.sha256(raw).hexdigest() == key for key, raw in rows)


def test_body_replay_rejects_sensitive_fields_and_changed_history():
    from gridlab.runtime.testnet_exit_receipts import store_exit_receipts

    with closing(sqlite3.connect(":memory:")) as db:

        def persist(raw):
            proof = dict(
                method="GET",
                path="/api/v3/order",
                status_code=200,
                sha256=hashlib.sha256(raw.encode()).hexdigest(),
            )
            store_exit_receipts(db, [proof], [raw])

        with pytest.raises(ValueError, match="credential"):
            persist('{"nested":{"apiKey":"fixture"}}')
        persist("[]")
        persist("[]")
        assert db.execute("SELECT COUNT(*) FROM testnet_exit_response_bodies").fetchone() == (1,)
        db.execute("UPDATE testnet_exit_response_bodies SET payload='tampered'")
        with pytest.raises(ValueError, match="hash mismatch"):
            persist("[]")
