"""Bounded offline Paper campaign. No transport or venue credentials."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import json
from pathlib import Path
from threading import RLock

from gridlab.accounting.allocation import allocation_funding_batch
from gridlab.canonical.order_decisions import OrderDecisionInput, decide_initial_orders
from gridlab.runtime.paper_current_safety import build_paper_current_safety_bundle
from gridlab.runtime.paper_snapshot_codec import encode_snapshot, decode_snapshot
from gridlab.runtime.paper_transaction import build_paper_accepted_order_transaction
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.paper_campaign_account import PaperCampaignAccount
from gridlab.runtime.paper_campaign_control import PaperCampaignControl, PaperGridControl
from gridlab.runtime.paper_campaign_plan import (
    PaperGridPlan,
    PaperGridWarmup,
    build_paper_campaign_plans,
)
from gridlab.runtime.paper_campaign_preflight import (
    PaperCampaignBudgets,
    PaperCampaignPreflight,
    PaperGridPreflight,
    preflight_paper_campaign,
)


@dataclass(frozen=True)
class CampaignPreview:
    campaign: str
    preflight: PaperCampaignPreflight
    plans: tuple[PaperGridPlan, ...]
    decision_time: DomainTime
    duration_ms: int
    warmups: tuple[PaperGridWarmup, ...]
    budgets: PaperCampaignBudgets

    def validate_start(self, confirmation: str, now: DomainTime):
        age = now.value - self.decision_time.value
        if confirmation != self.digest or not timedelta(0) <= age <= timedelta(seconds=3):
            raise ValueError("invalid or expired Paper confirmation")
        rebuilt = preview_campaign(self.campaign, self.preflight.grids, self.warmups,
                                   self.budgets, self.decision_time, self.duration_ms)
        if rebuilt != self:
            raise ValueError("Paper preview does not match canonical preflight")
        if any(now.value - r.observed_at.value > timedelta(seconds=30) for r in self.preflight.rules):
            raise ValueError("expired venue rules")

    @property
    def digest(self):
        return content_identity(
            "paper-campaign-preview/v1",
            {
                "campaign": self.campaign,
                "duration_ms": self.duration_ms,
                "decision_time": self.decision_time,
                "capital": self.preflight.capital,
                "budgets": self.budgets,
                "required": self.preflight.budgets_required,
                "warmups": self.warmups,
                "grids": [
                    (
                        p.grid_id,
                        p.symbol,
                        p.generation_identity,
                        p.activation.epoch.epoch_id,
                        p.execution_policy.identity,
                        g.allocation,
                        g.exchange_info.payload_sha256,
                    )
                    for p, g in zip(self.plans, self.preflight.grids, strict=True)
                ],
            },
        )


def preview_campaign(
    campaign: str,
    grids: tuple[PaperGridPreflight, ...],
    warmups: tuple[PaperGridWarmup, ...],
    budgets: PaperCampaignBudgets,
    now: DomainTime,
    duration_ms: int,
) -> CampaignPreview:
    preflight = preflight_paper_campaign(grids, now=now, budgets=budgets)
    plans = build_paper_campaign_plans(preflight, warmups, now=now)
    if not isinstance(campaign, str) or not campaign.strip():
        raise ValueError("Paper campaign identity required")
    preview = CampaignPreview(campaign, preflight, plans, now, duration_ms, tuple(warmups), budgets)
    _control(preview)
    return preview


def _control(request):
    return PaperCampaignControl(
        {p.symbol: PaperGridControl(p.symbol, p.generation_identity) for p in request.plans},
        request.duration_ms,
    )


class PaperCampaign:
    def __init__(self, account, control, preview):
        self.account = account
        self.control = control
        self.preview = preview
        self._lock = RLock()
        self._version = 0

    @classmethod
    def start(
        cls, path: Path, preview: CampaignPreview, confirmation: str, now: DomainTime, now_ms: int
    ):
        preview.validate_start(confirmation, now)
        control = _control(preview)
        control.start(now_ms, confirmed=True, preflight_passed=True)
        runs = {
            p.symbol: content_identity("paper-grid-run/v1", (preview.digest, p.grid_id))
            for p in preview.plans
        }
        account = PaperCampaignAccount.create(path, preview.digest, preview.preflight.capital, runs)
        campaign = cls(account, control, preview)
        with account._transaction() as (db, _, _, _, bound):
            db.execute(
                "CREATE TABLE paper_acceptances(symbol TEXT, transaction_id TEXT PRIMARY KEY, "
                "decision_id TEXT, safety_id TEXT, snapshot TEXT)"
            )
            for p, g in zip(preview.plans, preview.preflight.grids, strict=True):
                account._post(
                    db,
                    bound,
                    allocation_funding_batch(
                        run_id=runs[p.symbol],
                        allocation_id=p.symbol,
                        grid_plan_epoch_id=p.activation.epoch.epoch_id,
                        source_event_id="opening:" + p.grid_id,
                        event_time=now,
                        processing_position=1,
                        assets={
                            "USDT": ExactDecimal.parse(
                                format(g.allocation, "f"), kind="native_asset_quantity"
                            )
                        },
                    ),
                )
            campaign._save(db, "start")
        return campaign

    def _save(self, db, reason):
        self._version = db.execute(
            "INSERT INTO paper_control(checkpoint,reason) VALUES(?,?)",
            (json.dumps(self.control.checkpoint(), sort_keys=True), reason),
        ).lastrowid

    def _check_writer(self, db):
        if db.execute("SELECT max(version) FROM paper_control").fetchone()[0] != self._version:
            raise ValueError("stale Paper writer")

    def _change(self, reason, action):
        with self._lock:
            try:
                with self.account._transaction() as (db, _, _, frozen, runs):
                    if frozen:
                        raise ValueError("Paper recovery frozen")
                    self._check_writer(db)
                    result = action(db, runs)
                    self._save(db, reason)
                return result
            except Exception:
                self.control.freeze_for_restart(self.control.last_clock_ms)
                raise

    def observe(self, symbol, generation, input_ms, quiet, now_ms):
        self._change(
            "market:" + symbol,
            lambda db, runs: self.control.observe(
                symbol, generation, input_ms, quiet=quiet, now_ms=now_ms
            ),
        )

    def stop(self, now_ms, symbol=None):
        self._change(
            "stop:" + (symbol or "account"),
            lambda db, runs: (
                self.control.stop_account(now_ms)
                if symbol is None
                else self.control.stop_grid(symbol, now_ms)
            ),
        )

    def pause(self, symbol, now_ms):
        self._change("pause:" + symbol, lambda db, runs: self.control.pause(symbol, now_ms))

    def continue_flat(self, now_ms, *, confirmation):
        """Only reconciled flat campaigns on the same monotonic clock can return paused."""
        with self._lock:
            try:
                with self.account._transaction() as (db, opening, remaining, frozen, runs):
                    self._check_writer(db)
                    if not frozen or confirmation != self.preview.digest:
                        raise ValueError("frozen recovery requires matching confirmation")
                    if opening != self.preview.preflight.capital or remaining != self.preview.preflight.unallocated:
                        raise ValueError("Paper opening balance mismatch")
                    for grid in self.preview.preflight.grids:
                        state = self.account._state(db, grid.symbol, runs[grid.symbol])
                        if (state.processing_position != 1 or state.balance("USDT") != grid.allocation
                                or state.managed_orders or state.reservations or state.lots):
                            raise ValueError("Paper recovery requires reconciliation of pending effects")
                    self.control.continue_after_reconciliation(now_ms, confirmed=True, reconciled=True)
                    db.execute("UPDATE paper_account SET frozen=0")
                    self._save(db, "reconciled-flat")
            except Exception:
                self.control.freeze_for_restart(self.control.last_clock_ms)
                raise

    def resume(self, symbol, now_ms, *, confirmed):
        self._change(
            "resume:" + symbol,
            lambda db, runs: self.control.resume(symbol, now_ms, confirmed=confirmed),
        )

    def accept_initial(self, symbol, *, inputs, cause, command, accepted, snapshot, now_ms):
        """Check the current canonical decision before committing simulator effects."""

        def admit(db, runs):
            if not self.control.can_dispatch(symbol, now_ms):
                raise ValueError("Paper dispatch inhibited")
            plan = next(p for p in self.preview.plans if p.symbol == symbol)
            allocation = self.account._state(db, symbol, runs[symbol])
            epoch = plan.activation.epoch
            if (
                inputs.allocation != allocation
                or inputs.active_epoch != epoch
                or inputs.execution_policy != plan.execution_policy
                or inputs.market_binding.symbol != symbol
                or inputs.market_binding.market_generation_identity != plan.generation_identity
                or cause.generation_id != plan.generation_identity
                or inputs.decision_time != accepted.accepted_at
            ):
                raise ValueError("Paper acceptance does not match the current grid")
            bundle = build_paper_current_safety_bundle(inputs)
            decision = decide_initial_orders(
                OrderDecisionInput(
                    schema_version="order-decision-input/v3",
                    run_id=runs[symbol],
                    allocation_id=symbol,
                    epoch=epoch,
                    allocation=allocation,
                    cause=cause,
                    fee_policy_id=plan.execution_policy.identity,
                    initial_roles=plan.execution_policy.initial_roles,
                    safety_evaluation=bundle.safety,
                )
            )
            if decision.refusal_reason or command.exact_order_intent not in decision.intents:
                raise ValueError("Paper command lacks canonical decision authority")
            transaction = build_paper_accepted_order_transaction(
                command=command,
                accepted=accepted,
                profile=inputs.profile,
                policy=plan.execution_policy,
                allocation=allocation,
                snapshot=snapshot,
                processing_position=allocation.processing_position + 1,
                venue_minimum_quantity=ExactDecimal.parse(
                    format(epoch.venue_rules.minimum_quantity.decimal, "f"),
                    kind="native_asset_quantity",
                ),
            )
            for batch in transaction.allocation_batches:
                self.account._post(db, runs, batch)
            db.execute(
                "INSERT INTO paper_acceptances VALUES(?,?,?, ?,?)",
                (
                    symbol,
                    transaction.transaction_id,
                    decision.decision_id,
                    bundle.input_identity,
                    encode_snapshot(snapshot),
                ),
            )
            return transaction

        return self._change("accept:" + symbol, admit)

    @classmethod
    def recover(cls, path, preview):
        account = PaperCampaignAccount.recover(path, preview.digest)
        with account._transaction() as (db, *_):
            row = db.execute(
                "SELECT checkpoint FROM paper_control ORDER BY version DESC LIMIT 1"
            ).fetchone()
            if not row:
                raise ValueError("incomplete Paper activation")
            control = PaperCampaignControl.restore(json.loads(row[0]))
            if {s: g.generation for s, g in control.grids.items()} != {
                p.symbol: p.generation_identity for p in preview.plans
            } or control.duration_ms != preview.duration_ms:
                raise ValueError("Paper control checkpoint conflicts with preview")
            for symbol, payload in db.execute("SELECT symbol,snapshot FROM paper_acceptances"):
                snapshot = decode_snapshot(payload)
                if (
                    symbol != snapshot.base_asset + snapshot.quote_asset
                    or symbol not in control.grids
                ):
                    raise ValueError("Paper simulator recovery symbol mismatch")
            recovered = cls(account, control, preview)
            recovered._save(db, "recovered-frozen")
        return recovered
