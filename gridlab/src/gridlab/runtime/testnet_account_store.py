"""Durable configuration binding for an isolated Spot Testnet account."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from gridlab.canonical._identity import content_identity
from gridlab.runtime.testnet_profiles import TestnetAccountManifest, TestnetGridProfile


_STORE_SCHEMA = "testnet-account-store/v1"


@dataclass(frozen=True, slots=True)
class TestnetGridRunBinding:
    account_scope_id: str
    generation_id: str
    campaign_id: str
    manifest_id: str
    canonical_allocation_id: str
    run_id: str
    profile: TestnetGridProfile


def testnet_account_scope_id(manifest: TestnetAccountManifest) -> str:
    return content_identity(
        "binance-spot-testnet-logical-account/v1",
        {"environment": manifest.environment, "logical_account": manifest.logical_account_id},
    )


class SQLiteTestnetAccountStore:
    """Pin immutable settings to a campaign and its authenticated account generation."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            tables = {
                name
                for (name,) in connection.execute(
                    "SELECT name FROM sqlite_schema WHERE type = 'table' "
                    "AND name NOT LIKE 'sqlite_%'"
                )
            }
            if tables:
                self._validate_existing_schema(connection, tables)
                return
            connection.execute(
                """
                CREATE TABLE testnet_account_metadata (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    schema_version TEXT NOT NULL,
                    logical_account_id TEXT
                )
                """
            )
            connection.execute(
                "INSERT INTO testnet_account_metadata VALUES (1, ?, NULL)",
                (_STORE_SCHEMA,),
            )
            connection.execute(
                """
                CREATE TABLE testnet_manifest_snapshots (
                    manifest_id TEXT PRIMARY KEY NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE testnet_campaigns (
                    campaign_id TEXT PRIMARY KEY NOT NULL,
                    generation_id TEXT NOT NULL,
                    manifest_id TEXT NOT NULL
                        REFERENCES testnet_manifest_snapshots(manifest_id)
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def _validate_existing_schema(connection: sqlite3.Connection, tables: set[str]) -> None:
        if not {
            "testnet_account_metadata",
            "testnet_manifest_snapshots",
            "testnet_campaigns",
        }.issubset(tables):
            raise ValueError("legacy or incompatible Testnet account store")
        schema = connection.execute(
            "SELECT schema_version FROM testnet_account_metadata WHERE singleton = 1"
        ).fetchone()
        if schema != (_STORE_SCHEMA,):
            raise ValueError("incompatible Testnet account store schema")

    def pin_campaign(
        self, campaign_id: str, generation_id: str, manifest: TestnetAccountManifest
    ) -> None:
        if not campaign_id or not generation_id:
            raise ValueError("campaign and account generation identities are required")
        manifest_id = manifest.manifest_id
        payload = json.dumps(manifest.to_payload(), separators=(",", ":"), sort_keys=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            (account_id,) = connection.execute(
                "SELECT logical_account_id FROM testnet_account_metadata WHERE singleton = 1"
            ).fetchone()
            if account_id is None:
                connection.execute(
                    "UPDATE testnet_account_metadata SET logical_account_id = ? "
                    "WHERE singleton = 1",
                    (manifest.logical_account_id,),
                )
            elif account_id != manifest.logical_account_id:
                raise ValueError("manifest logical account differs from the store's account")

            campaign = connection.execute(
                "SELECT generation_id, manifest_id FROM testnet_campaigns WHERE campaign_id = ?",
                (campaign_id,),
            ).fetchone()
            if campaign is not None and campaign != (generation_id, manifest_id):
                raise ValueError("campaign already pinned to another generation or manifest")

            connection.execute(
                "INSERT INTO testnet_manifest_snapshots VALUES (?, ?) "
                "ON CONFLICT(manifest_id) DO NOTHING",
                (manifest_id, payload),
            )
            stored = connection.execute(
                "SELECT payload_json FROM testnet_manifest_snapshots WHERE manifest_id = ?",
                (manifest_id,),
            ).fetchone()
            if stored != (payload,):
                raise ValueError("stored manifest content differs from its pinned identity")
            if campaign is None:
                connection.execute(
                    "INSERT INTO testnet_campaigns VALUES (?, ?, ?)",
                    (campaign_id, generation_id, manifest_id),
                )

    def load_pinned_manifest(self, campaign_id: str, generation_id: str) -> TestnetAccountManifest:
        with closing(self._connect()) as connection:
            pinned = connection.execute(
                """
                SELECT campaign.generation_id, campaign.manifest_id, manifest.payload_json,
                       account.logical_account_id
                FROM testnet_campaigns AS campaign
                JOIN testnet_manifest_snapshots AS manifest USING (manifest_id)
                JOIN testnet_account_metadata AS account ON account.singleton = 1
                WHERE campaign.campaign_id = ?
                """,
                (campaign_id,),
            ).fetchone()
        if pinned is None:
            raise ValueError("no pinned manifest for this campaign")
        pinned_generation, manifest_id, payload, account_id = pinned
        if generation_id != pinned_generation:
            raise ValueError("account generation differs from the pinned campaign")
        manifest = TestnetAccountManifest.from_payload(json.loads(payload))
        if manifest.manifest_id != manifest_id or manifest.logical_account_id != account_id:
            raise ValueError("pinned manifest does not match the stored account and identity")
        return manifest

    def load_grid_run(
        self, campaign_id: str, generation_id: str, grid_id: str
    ) -> TestnetGridRunBinding:
        manifest = self.load_pinned_manifest(campaign_id, generation_id)
        profile = next((profile for profile in manifest.grids if profile.grid_id == grid_id), None)
        if profile is None:
            raise ValueError("grid is outside the pinned campaign manifest")
        account_scope_id = testnet_account_scope_id(manifest)
        canonical_allocation_id = content_identity(
            "binance-spot-testnet-grid-allocation/v1",
            {
                "account_scope_id": account_scope_id,
                "generation_id": generation_id,
                "campaign_id": campaign_id,
                "manifest_id": manifest.manifest_id,
                "grid_id": profile.grid_id,
                "allocation_label": profile.allocation_id,
            },
        )
        run_id = content_identity(
            "binance-spot-testnet-grid-run/v1",
            {
                "account_scope_id": account_scope_id,
                "generation_id": generation_id,
                "campaign_id": campaign_id,
                "manifest_id": manifest.manifest_id,
                "grid_id": profile.grid_id,
                "allocation_id": canonical_allocation_id,
                "effective_profile_id": profile.effective_profile_id,
            },
        )
        return TestnetGridRunBinding(
            account_scope_id=account_scope_id,
            generation_id=generation_id,
            campaign_id=campaign_id,
            manifest_id=manifest.manifest_id,
            canonical_allocation_id=canonical_allocation_id,
            run_id=run_id,
            profile=profile,
        )
