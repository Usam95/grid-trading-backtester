"""Account-wide Testnet transition reservations under the campaign owner lock."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import json

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_campaign_control import CampaignBlocked
from gridlab.runtime.testnet_observation import _write_json


_VERSION = "testnet-account-epoch-reservations/v1"
_COOLDOWN = timedelta(minutes=2)
# Shared across Testnet campaigns and symbols. Per-grid policy still applies.
_LIMIT = 12


class AccountEpochBudget:
    """Keep reservations even when activation, acknowledgement or closeout fails."""

    def __init__(self, authority: Path, at: DomainTime):
        self.path = authority.with_suffix(".epochs.json")
        self.owner = authority.stem
        self.records: list[dict[str, str]] = []
        self.last: datetime | None = None
        self.count = 0
        if not self.path.exists():
            # Old authority markers only reference the latest campaign. A missing
            # file cannot prove zero activations, even if the marker is missing too.
            self.migration = at.value
            self._persist()
            return
        data = self._read()
        self.migration = datetime.fromisoformat(data["migration"])
        if self.migration.tzinfo is None or self.migration > at.value:
            raise CampaignBlocked("invalid Testnet epoch migration time")
        for row in data["reservations"]:
            self._append(row)
        if self.last and self.last > at.value:
            raise CampaignBlocked("Testnet epoch clock regressed")

    def _read(self):
        data = json.loads(self.path.read_text(encoding="utf-8"))
        digest = data.pop("digest")
        if (
            set(data) != {"owner", "migration", "reservations"}
            or data["owner"] != self.owner
            or not isinstance(data["reservations"], list)
            or digest != content_identity(_VERSION, data)
        ):
            raise CampaignBlocked("unverified account epoch reservations")
        return data

    def _persist(self) -> None:
        data = dict(
            owner=self.owner, migration=self.migration.isoformat(), reservations=self.records
        )
        _write_json(self.path, {**data, "digest": content_identity(_VERSION, data)})

    def available(self, at: DomainTime) -> bool:
        midnight = self.migration.replace(hour=0, minute=0, second=0, microsecond=0)
        if at.value < midnight + timedelta(days=1) + _COOLDOWN:
            return False
        return self.last is None or (
            at.value >= self.last + _COOLDOWN
            and (at.value.date() != self.last.date() or self.count < _LIMIT)
        )

    def _append(self, row: dict[str, str]) -> None:
        if (
            set(row) != {"campaign", "source", "successor", "at"}
            or not all(isinstance(v, str) and v.strip() for v in row.values())
            or row["source"] == row["successor"]
            or any(r["successor"] == row["successor"] for r in self.records)
        ):
            raise CampaignBlocked("invalid or repeated account epoch reservation")
        at = DomainTime(datetime.fromisoformat(row["at"]))
        if not self.available(at):
            raise CampaignBlocked("Testnet account transition budget unavailable")
        self.count = self.count + 1 if self.last and self.last.date() == at.value.date() else 1
        self.last = at.value
        self.records.append(row)

    def reserve(self, campaign: str, source: str, successor: str, at: DomainTime) -> None:
        # Do not recreate lost evidence from a cached count. The account lock
        # excludes competing owners throughout this read, write and activation.
        data = self._read()
        if data["migration"] != self.migration.isoformat() or data["reservations"] != self.records:
            raise CampaignBlocked("account epoch reservations changed during campaign")
        self._append(
            dict(campaign=campaign, source=source, successor=successor, at=at.value.isoformat())
        )
        self._persist()

    def check_activation_day(self, at: DomainTime) -> None:
        if self.last is None or at.value < self.last or at.value.date() != self.last.date():
            raise CampaignBlocked("Testnet epoch reservation clock changed before activation")
