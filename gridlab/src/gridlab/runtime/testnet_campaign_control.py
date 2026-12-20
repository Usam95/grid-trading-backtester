"""Account authority and cancellation-only recovery shared by campaign entry points."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import os
import sqlite3
import sys
from typing import Any
from pathlib import Path

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet import TestnetGeneration, TestnetPlanAuthorization, TestnetPlanPreview
from gridlab.runtime.testnet_observation import _write_json
from gridlab.runtime.testnet_campaign_dispatch import (
    TestnetCampaignPreviewSet,
    authorize_campaign_preview_set,
)
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner
from gridlab.runtime.testnet_profiles import TestnetAccountManifest


class CampaignBlocked(RuntimeError):
    """The host cannot establish or continue trading authority."""


def _local_wal_path(path: Path) -> bool:
    # This opt-in profile has only been qualified on Windows fixed drives.
    if os.name != "nt":
        return False
    import ctypes

    resolved = path.resolve()
    return (
        not str(resolved).startswith(("//", "\\\\"))
        and ctypes.windll.kernel32.GetDriveTypeW(resolved.anchor) == 3  # DRIVE_FIXED
    )


@contextmanager
def new_campaign_journal(path: Path) -> Iterator[str]:
    """Choose storage only for a fresh local campaign and retain its WAL across drains."""
    mode = os.environ.get("GRIDLAB_TESTNET_CAMPAIGN_JOURNAL", "delete")
    if mode not in {"delete", "wal"}:
        raise CampaignBlocked("unsupported campaign journal mode")
    if mode == "wal":
        if sqlite3.sqlite_version_info < (3, 51, 3):
            raise CampaignBlocked("campaign WAL requires SQLite 3.51.3 or later")
        if not _local_wal_path(path):
            raise CampaignBlocked("campaign WAL requires local storage")
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise CampaignBlocked("campaign journal already exists")
    try:
        path.touch(exist_ok=False)
    except FileExistsError as exc:
        raise CampaignBlocked("campaign database already exists") from exc
    with closing(sqlite3.connect(path)) as keeper:
        if mode == "wal" and keeper.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
            raise CampaignBlocked("campaign WAL unavailable")
        if mode == "wal":
            # Switching journal modes alone does not attach this connection
            # to the WAL. Finish a read without retaining a snapshot so that
            # transient writer closures cannot repeatedly tear down the WAL.
            keeper.execute("SELECT COUNT(*) FROM sqlite_schema").fetchall()
        # Verify the defaults seen by an independent writer, not a local override.
        with closing(sqlite3.connect(path)) as writer:
            if writer.execute("PRAGMA synchronous").fetchone()[0] < 2:
                raise CampaignBlocked("campaign writers require FULL synchronization")
            if writer.execute("PRAGMA journal_mode").fetchone() != (mode,):
                raise CampaignBlocked("campaign journal mode differs from the requested mode")
        yield mode


def _read_json(path: Path) -> dict[str, Any]:
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise CampaignBlocked("campaign file must be a JSON object")
    return result


def _account_owner(evidence) -> str:
    body = evidence.body
    if (
        not isinstance(body, Mapping)
        or body.get("accountType") != "SPOT"
        or body.get("canTrade") is not True
        or type(body.get("uid")) is not int
        or body["uid"] <= 0
    ):
        raise CampaignBlocked(
            "signed account evidence did not establish a trade-enabled Spot Testnet UID"
        )
    return hashlib.sha256(f"gridlab:binance:spot:testnet:{body['uid']}".encode("ascii")).hexdigest()


@contextmanager
def _account_authority(owner: str, campaign_id: str, *, root: Path | None = None) -> Iterator[Path]:
    home = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path.home() / ".local" / "state"
    root = root or home / "GridLab" / "binance-spot-testnet"
    root.mkdir(exist_ok=True, parents=True)
    with (root / f"{owner}.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise CampaignBlocked("another local process owns this Testnet account") from exc
        marker = root / f"{owner}.json"
        if marker.exists():
            prior = _read_json(marker)
            if prior.get("active") and prior.get("campaign_id") != campaign_id:
                raise CampaignBlocked(
                    "an earlier campaign lacks authenticated closeout for this account"
                )
        yield marker


def _time(value: str) -> DomainTime:
    return DomainTime(datetime.fromisoformat(value.replace("Z", "+00:00")))


def _prepare_final_recovery(directory, application, opening, status, lock_record):
    """Keep the original custody and history before STOP publication replaces live files."""
    retained = _read_json(directory / "retained-custody.json")
    if not (
        lock_record.get("stage") == opening["stage"] == "t07final"
        and status["campaign_id"] == opening["campaign_id"] == lock_record["campaign_id"]
        and status["generation_id"] == opening["generation_id"]
        and retained == status.get("retained_custody")
        and retained["outside_new_grids"] is True
        and retained["order_authority"] is False
        and retained["trade_cursors"] == opening["opening_trade_cursors"]
        and Decimal(opening["protected_quote_usdt"])
        == Decimal(opening["manifest"]["unallocated_quote"]["value"])
    ):
        raise CampaignBlocked("final STOP recovery custody differs")
    for name in ("status.json", "financial-terminal.json"):
        source = directory / name
        if not source.exists():
            continue
        raw = source.read_bytes()
        frozen = directory / "frozen-unresolved" / name
        if frozen.is_file() and frozen.read_bytes() == raw:
            continue
        history = directory / "stop-recovery-history"
        history.mkdir(exist_ok=True)
        target = history / f"{hashlib.sha256(raw).hexdigest()}-{name}"
        if not target.exists():
            with target.open("xb") as stream:
                stream.write(raw)
        if target.read_bytes() != raw:
            raise CampaignBlocked("final STOP history differs")
    application.private_geometry = True
    application.private_identity = (
        opening["stage"],
        opening["campaign_id"],
        opening["account_owner"],
    )
    application.fill_reactions.update(status.get("fill_reactions", {}))
    for field in ("started_at", "deadline", "adaptation_history", "adaptation_policy", "strategy"):
        if field in status:
            application.status[field] = status[field]
    application.status.update(retained_custody=retained, readiness_passed=False)


def _final_recovery_marker(directory, application, opening):
    """Release the lock only against the newly reconciled, unqualified STOP."""
    from gridlab.runtime.testnet_private_policy import DURATIONS

    check = application.last_checkpoint
    status = application.status
    ledger = _read_json(directory / "financial-terminal.json")
    digest = ledger.pop("source_checkpoint_id")
    protected = Decimal(opening["protected_quote_usdt"])
    quote = sum(
        (
            v.decimal
            for _, balances in check.grid_balances
            for asset, v in balances
            if asset == "USDT"
        ),
        protected,
    )
    if not (
        check.ready_for_admission
        and status["state"] == "STOPPED"
        and status["reconciled"] is True
        and status["readiness_passed"] is False
        and status["order_authority"] is False
        and status["private_handoff_pending"] is False
        and status["reason"] == "recovered_stop"
        and digest == content_identity("testnet-offline-source-checkpoint/v1", ledger)
        and ledger["campaign_id"] == opening["campaign_id"]
        and ledger["generation_id"] == opening["generation_id"] == check.generation_id
        and ledger["manifest"] == opening["manifest"]
        and ledger["account_stop_state"]["status"] == "STOPPED"
        and ledger["report_readiness"]["consistent"] is True
        and ledger["source_coverage_complete"] is True
        and not ledger["unsettled_native_deltas"]
        and not ledger["unexplained_native_differences"]
        and status["financial_checkpoint"]["cutoff"] == ledger["cutoff"]
        and Decimal(ledger["expected_unallocated_balances"]["USDT"]) == protected
        and quote
        == Decimal(ledger["observed_account_balances"]["USDT"])
        == Decimal(ledger["canonical_account_balances"]["USDT"])
        and status["retained_custody"] == _read_json(directory / "retained-custody.json")
    ):
        raise CampaignBlocked("recovered final STOP has incomplete financial evidence")
    return {
        "campaign_id": opening["campaign_id"],
        "active": False,
        "stage": "t07final",
        "duration_seconds": DURATIONS["t07final"],
        "evidence_directory": str(directory.resolve()),
        "qualified": False,
        "readiness_passed": False,
        "minimum_unallocated_quote": format(quote, "f"),
        "retained_custody": status["retained_custody"],
    }


def recover_for_closeout(
    directory: Path,
    io,
    *,
    application_factory: Callable,
    lock_root: Path | None = None,
) -> bool:
    opening = _read_json(directory / "opening.json")
    saved = _read_json(directory / "authorization.json")
    preview = _read_json(directory / "preview.json")
    status = _read_json(directory / "status.json")
    campaign_id = opening["campaign_id"]
    owner = _account_owner(io.account_evidence)
    if owner != opening["account_owner"] or not io.clock_ready:
        raise CampaignBlocked(
            "STOP recovery requires the original authenticated account and a calibrated clock"
        )
    prior_generation = dict(saved["generation"])
    prior_generation["established_at"] = _time(prior_generation["established_at"])
    generation = TestnetGeneration(**prior_generation)
    if (
        io.generation.credential_fingerprint != generation.credential_fingerprint
        or io.generation.key_vault_version != generation.key_vault_version
        or generation.generation_id != opening["generation_id"]
    ):
        raise CampaignBlocked("STOP recovery requires the original campaign credential generation")
    manifest = TestnetAccountManifest.from_payload(opening["manifest"])

    with _account_authority(owner, campaign_id, root=lock_root) as authority:
        lock_record = _read_json(authority)
        if lock_record.get("campaign_id") != campaign_id or not lock_record.get("active"):
            raise CampaignBlocked("the account has no pending closeout for this campaign")
        database = directory / "campaign.sqlite3"
        if not database.is_file():
            raise CampaignBlocked("campaign database is unavailable for STOP recovery")
        runner = TestnetCampaignRunner(
            database,
            campaign_id=campaign_id,
            generation_id=generation.generation_id,
            clock=io.clock,
        )
        runner.admission.request_stop(grid_id=None, requested_at=io.clock())
        if runner.manifest != manifest:
            raise CampaignBlocked("saved campaign profile differs from the durable manifest")
        grids = {
            grid["grid_id"]: TestnetPlanPreview.from_payload(grid["preview"])
            for grid in preview["grids"]
        }
        bindings = tuple(
            runner.admission.account_store.load_grid_run(
                campaign_id, generation.generation_id, profile.grid_id
            )
            for profile in manifest.grids
        )
        preview_set = TestnetCampaignPreviewSet.build(
            manifest=manifest,
            campaign_id=campaign_id,
            account_scope_id=runner.account_scope_id,
            account_generation_id=generation.generation_id,
            bindings=bindings,
            previews_by_grid=grids,
        )
        stored_authorizations = {
            grid_id: TestnetPlanAuthorization.from_payload(payload)
            for grid_id, payload in saved["grids"].items()
        }
        one = next(iter(stored_authorizations.values()))
        authorization = authorize_campaign_preview_set(
            preview_set,
            confirmed=True,
            confirmed_preview_set_digest=preview["preview_set_digest"],
            operator_id=one.operator_id,
            confirmed_at=one.confirmed_at,
            expires_at=_time(saved["original_deadline"]),
        )
        if authorization.authorization_id != saved["authorization_id"] or (
            dict(authorization.grid_authorizations) != stored_authorizations
        ):
            raise CampaignBlocked(
                "STOP recovery authorization does not match the saved exact preview"
            )
        routes = io.make_routes(preview_set, authorization, generation=generation, cancel_only=True)
        application = application_factory(
            directory,
            campaign_id,
            status["source_revision"],
            io,
            runner,
            opening["opening_trade_cursors"],
        )
        application.orders.extend(status.get("orders", []))
        final = opening["stage"] == "t07final"
        if final:
            _prepare_final_recovery(directory, application, opening, status, lock_record)
        # A reset or lost history must not attach old ownership to a fresh
        # venue account. No cancellation is sent before this trade overlap.
        if not application.reconcile().overlap.complete:
            raise CampaignBlocked(
                "signed trade overlap cannot establish the original campaign account generation"
            )
        clean = application.closeout(routes, "recovered_stop")
        if clean and final:
            _write_json(authority, _final_recovery_marker(directory, application, opening))
        elif clean:
            _write_json(
                authority,
                {
                    "campaign_id": campaign_id,
                    "active": False,
                    "stage": opening["stage"],
                    "qualified": False,
                },
            )
        return clean
