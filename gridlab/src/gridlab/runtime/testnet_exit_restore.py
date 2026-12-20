"""Restore a released pair into a durable successor reservation. No transport authority."""

from contextlib import closing
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
import json
from pathlib import Path
import re
import sqlite3

from gridlab.accounting.allocation import apply_posting_batch, restore_paired_sell_batch
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.order_decisions import _strategy_intent_id
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.contracts import ManagedCommandIntent, CommandIntentKind
from gridlab.runtime.isolated import _decode_intent, _encode_intent
from gridlab.runtime.testnet import TestnetPlanPreview, TestnetPlanAuthorization, preview_plan
from gridlab.persistence.allocation_journal import _encode_batch
from gridlab.runtime.testnet_campaign_control import _account_authority
from gridlab.runtime.testnet_exit_lineage import (
    origin_marker,
    ReleasedExit,
    previous_exit,
    source_identity,
    journal_path,
)
from gridlab.runtime.testnet_rules import testnet_exchange_info_source
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
from gridlab.runtime.testnet_stopped_exit import StoppedExit, _projection, stopped_exit
from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules


@dataclass(frozen=True, slots=True)
class ExitReview:
    owner: str
    campaign: str
    generation: str
    checkpoint: str
    observed_at: DomainTime
    rules: TestnetSymbolVenueRules
    bid: Decimal
    cancelled_order: str
    executed: Decimal
    balances: dict[str, Decimal]
    free_base: Decimal
    open_orders: tuple[str, ...]
    stop: bool
    prior: ReleasedExit | None = None


@dataclass(frozen=True, slots=True)
class RestoredExit:
    obligation: str
    lot: str
    order_id: str
    quantity: Decimal
    price: Decimal
    position: int
    fingerprint: str
    command: ManagedCommandIntent
    preview: TestnetPlanPreview
    prior: ReleasedExit | None = None

    @property
    def order_authority(self) -> bool:
        return False


def _check(lot: StoppedExit, ledger: dict, review: ExitReview, at: DomainTime) -> None:
    rules = review.rules.evidence
    if not (
        re.fullmatch("[0-9a-f]{64}", review.owner)
        and review.owner == lot.account_owner
        and review.campaign.strip()
        and review.campaign != lot.campaign_id
        and review.generation.strip()
        and review.generation != lot.generation_id
        and review.checkpoint.strip()
        and review.stop is False
        and review.open_orders == ()
        and review.cancelled_order == lot.sell_venue_order_id
        and review.executed == lot.pair.cumulative_sold_base_quantity
        and review.balances
        == {a: Decimal(v) for a, v in ledger["observed_account_balances"].items()}
        and review.balances[lot.pair.base_asset] >= review.free_base >= lot.quantity > 0
        and datetime.fromisoformat(ledger["cutoff"]) <= review.observed_at.value
        and all(
            timedelta(0) <= at.value - t.value < timedelta(seconds=5)
            for t in (review.observed_at, rules.observed_at)
        )
    ):
        raise ValueError("unreconciled, stopped or stale restoration")
    if not (
        review.rules.symbol == lot.symbol
        and rules.environment == "testnet"
        and rules.source == testnet_exchange_info_source(lot.symbol)
        and rules.symbol_status == "TRADING"
        and rules.spot_trading_allowed
        and rules.limit_maker_supported
        and not rules.contradictory
        and not rules.foreign_open_orders
        and (rules.max_open_orders is None or rules.max_open_orders >= 1)
        and 0 < review.bid < lot.target
    ):
        raise ValueError("restored sell requires current maker eligibility")
    price, qty = Fraction(lot.target), Fraction(lot.quantity)
    for value, lower, upper in (
        (price, rules.minimum_price, rules.maximum_price),
        (qty, rules.minimum_quantity, rules.maximum_quantity),
        (price * qty, rules.minimum_notional, rules.maximum_notional),
    ):
        if value < lower.decimal or (upper and value > upper.decimal):
            raise ValueError("retain original inventory outside venue bounds")
    if price % Fraction(rules.tick_size.decimal) or qty % Fraction(rules.step_size.decimal):
        raise ValueError("unaligned restoration cannot round away custody")


def _preview(source, lot, original, review, identity, order, at):
    (source_preview,) = json.loads((source / "preview.json").read_bytes())["grids"]
    previous = TestnetPlanPreview.from_payload(source_preview["preview"])
    prior = TestnetPlanAuthorization.from_payload(
        json.loads((source / "authorization.json").read_bytes())["grids"][lot.grid_id]
    )
    if previous.preview_digest != prior.preview_digest:
        raise ValueError("original paired exit preview provenance mismatch")
    if previous.epoch_id != lot.pair.origin_epoch_id:
        from gridlab.runtime.testnet_exit_epoch import successor_exit_preview

        previous, prior = successor_exit_preview(source, lot, previous)
    if not (
        previous.preview_digest == prior.preview_digest
        and previous.run_id == lot.run_id
        and previous.allocation_id == lot.allocation_id
        and previous.generation_id == lot.generation_id
        and previous.symbol == lot.symbol
        and previous.epoch_id == lot.pair.origin_epoch_id
        and original.command_id == lot.sell_command_id
        and original.exact_order_intent is not None
    ):
        raise ValueError("original paired exit preview provenance mismatch")
    exact = replace(
        original.exact_order_intent,
        cause_id="restored-exit/" + identity,
        venue_rules_id=review.rules.evidence.evidence_id,
        base_quantity=ExactDecimal.parse(format(lot.quantity, "f"), kind="base_quantity"),
    )
    exact = replace(exact, strategy_intent_id=_strategy_intent_id(exact))
    command = ManagedCommandIntent(
        schema_version="runtime-command-intent/v3",
        environment="testnet",
        command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
        causation_id=exact.cause_id,
        correlation_id=content_identity("testnet-restoration-review/v1", review),
        active_epoch_id=exact.epoch_id,
        proposed_epoch_id=None,
        managed_order_id=order,
        side="SELL",
        quantity=exact.base_quantity,
        price=exact.price,
        order_style="LIMIT",
        strategy_intent_id=exact.strategy_intent_id,
        exact_order_intent=exact,
    )
    plan = preview_plan(
        epoch_id=exact.epoch_id,
        symbol=lot.symbol,
        generation_id=review.generation,
        rules=review.rules.evidence,
        rungs=(command,),
        previewed_at=at,
        expires_at=DomainTime(
            min(review.observed_at.value, review.rules.evidence.observed_at.value)
            + timedelta(seconds=5)
        ),
        run_id=lot.run_id,
        allocation_id=lot.allocation_id,
        configuration_id=previous.configuration_id,
        risk_limits_identity=previous.risk_limits_identity,
    )
    return command, plan


def restore_exit(
    source: Path,
    owner_root: Path,
    review: ExitReview,
    at: DomainTime,
    *,
    on_review: Callable[[sqlite3.Connection, RestoredExit], None] | None = None,
) -> RestoredExit:
    """Rebuild the original projection and claim once in the account's recovery journal.

    The caller supplies its account lock directory. This step never revives old
    authority or asks a venue to execute. The stored batch is a reservation only.
    """
    lot = stopped_exit(source)
    terminal = (source / "financial-terminal.json").read_bytes()
    ledger = json.loads(terminal)
    _check(lot, ledger, review, at)
    with _account_authority(lot.account_owner, review.campaign, root=owner_root) as authority:
        if not authority.is_file():
            raise ValueError("missing predecessor authority")
        marker = json.loads(authority.read_bytes())
        prior_exit = previous_exit(authority, marker, lot)
        if prior_exit != review.prior:
            raise ValueError("restored exit predecessor changed")
        if prior_exit:
            if (
                review.campaign == prior_exit.campaign
                or review.observed_at.value <= datetime.fromisoformat(marker["cutoff"])
            ):
                raise ValueError("fresh exit review required after cancellation")
            marker = origin_marker(marker)
        if (
            marker.get("active") is not False
            or marker.get("campaign_id") != lot.campaign_id
            or marker.get("qualified") is not True
            or marker.get("readiness_passed") is not True
            or Path(marker["evidence_directory"]).resolve() != source.resolve()
        ):
            raise ValueError("predecessor lost account ownership")
        if (source / "financial-terminal.json").read_bytes() != terminal or stopped_exit(
            source
        ) != lot:
            raise ValueError("custody changed during inspection")
        uri = (source / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as prior:
            state = _projection(prior, ledger, ledger["grids"][0])
            ((raw,),) = prior.execute(
                "SELECT command_json FROM testnet_admission_outbox WHERE command_id=?",
                (lot.sell_command_id,),
            )
            original = _decode_intent(json.loads(raw))
        if state.fingerprint != lot.projection_fingerprint:
            raise ValueError("restoration projection changed")
        if prior_exit:
            state = prior_exit.replay(state, lot)
        identity = source_identity(lot, prior_exit)
        order = content_identity("testnet-restored-order/v1", identity)
        reservation = content_identity("testnet-restored-reservation/v1", identity)
        db_path = journal_path(authority, prior_exit, lot)
        SQLiteTestnetAdmissionStore(db_path)
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS testnet_restored_exits(
                obligation TEXT PRIMARY KEY, lot TEXT NOT NULL UNIQUE,
                source TEXT UNIQUE NOT NULL, campaign TEXT NOT NULL, generation TEXT NOT NULL,
                recorded TEXT NOT NULL, batch TEXT NOT NULL, projection TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS testnet_restoration_reviews(
                sequence INTEGER PRIMARY KEY, obligation TEXT NOT NULL,
                evidence TEXT NOT NULL UNIQUE, reviewed TEXT NOT NULL,
                command TEXT NOT NULL, preview TEXT NOT NULL, digest TEXT NOT NULL)""")
            row = db.execute(
                "SELECT * FROM testnet_restored_exits WHERE obligation=?", (lot.pair.obligation_id,)
            ).fetchone()
            recorded = DomainTime(datetime.fromisoformat(row[5])) if row else at
            if recorded.value > at.value:
                raise ValueError("restoration clock regressed")
            evidence = content_identity("testnet-exit-review/v1", review)
            previous = db.execute(
                """SELECT evidence, reviewed, command, preview, digest
                   FROM testnet_restoration_reviews WHERE obligation=?
                   ORDER BY sequence DESC LIMIT 1""",
                (lot.pair.obligation_id,),
            ).fetchone()
            if bool(previous) != bool(row):
                raise ValueError("incomplete restoration journal")
            reviewed = at
            if previous:
                if previous[4] != content_identity("restored-review/v1", (identity, *previous[:4])):
                    raise ValueError("altered prior review")
                last = DomainTime(datetime.fromisoformat(previous[1]))
                if at.value < last.value:
                    raise ValueError("review clock regressed")
                if evidence == previous[0]:
                    reviewed = last
                elif review.observed_at.value <= last.value:
                    raise ValueError("fresh reconciliation required")
            command, plan = _preview(source, lot, original, review, identity, order, reviewed)
            batch = restore_paired_sell_batch(
                allocation=state,
                cancelled_order_id=prior_exit.order if prior_exit else lot.pair.paired_order_id,
                order_id=order,
                reservation_id=reservation,
                source_event_id=identity,
                event_time=recorded,
            )
            successor = apply_posting_batch(state, batch)
            if not successor.last_invariants.passed:
                raise ValueError("restoration violates allocation invariants")
            values = (
                lot.pair.obligation_id,
                lot.pair.lot_id,
                identity,
                review.campaign,
                review.generation,
                recorded.value.isoformat(),
                json.dumps(_encode_batch(batch), sort_keys=True),
                successor.fingerprint,
            )
            if row is None:
                db.execute("INSERT INTO testnet_restored_exits VALUES(?,?,?,?,?,?,?,?)", values)
            elif row != values:
                raise ValueError("conflicting restoration claim or changed evidence")
            terms = (
                evidence,
                reviewed.value.isoformat(),
                json.dumps(_encode_intent(command), sort_keys=True),
                json.dumps(plan.to_payload(), sort_keys=True),
            )
            if previous is None or previous[0] != evidence:
                db.execute(
                    """INSERT INTO testnet_restoration_reviews
                    (obligation,evidence,reviewed,command,preview,digest) VALUES(?,?,?,?,?,?)""",
                    (
                        lot.pair.obligation_id,
                        *terms,
                        content_identity("restored-review/v1", (identity, *terms)),
                    ),
                )
            elif previous[:4] != terms:
                raise ValueError("restored preview differs on replay")
            restored = RestoredExit(
                lot.pair.obligation_id,
                lot.pair.lot_id,
                order,
                lot.quantity,
                lot.target,
                successor.processing_position,
                successor.fingerprint,
                command,
                plan,
                prior_exit,
            )
            if on_review is not None:
                on_review(db, restored)
            return restored
