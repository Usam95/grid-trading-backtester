"""Append-only, account-scoped storage for sanitized Testnet balance observations.

This store shares the runtime's SQLite database. It records exact canonical
JSON bodies and per-receipt provenance; identical balances at different times
remain separate observations.
"""

from __future__ import annotations

from collections.abc import Mapping
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import sqlite3
from contextlib import closing
from typing import Any, Iterator

from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore


_SCHEMA_VERSION = "testnet-balance-observation/v1"
_TABLE = "testnet_balance_observations"
_MAX_RECEIPT_ID_LENGTH = 256
_MAX_BALANCE_BODY_BYTES = 2 * 1024 * 1024
_MAX_METADATA_BYTES = 64 * 1024
_READ_BATCH_SIZE = 16
_VALIDATED_BODY_CACHE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class TestnetBalanceObservation:
    schema_version: str
    account_scope_id: str
    generation_id: str
    receipt_id: str
    received_at: str
    balance_body_json: str
    balance_body_sha256: str
    metadata_json: str
    metadata_sha256: str

    @property
    def balance_body(self) -> dict[str, Any]:
        return json.loads(self.balance_body_json)

    @property
    def metadata(self) -> dict[str, Any]:
        return json.loads(self.metadata_json)


@dataclass(frozen=True, slots=True)
class TestnetObservationStoreStats:
    observation_count: int
    distinct_balance_body_count: int
    balance_body_bytes: int
    metadata_bytes: int


class SQLiteTestnetObservationStore:
    """Durably append sanitized balances without touching trading state."""

    def __init__(
        self,
        path: str | Path,
        *,
        account_scope_id: str,
        generation_id: str,
    ) -> None:
        if (
            not isinstance(account_scope_id, str)
            or not account_scope_id
            or not isinstance(generation_id, str)
            or not generation_id
        ):
            raise ValueError("account scope and generation identities are required")
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._account_scope_id = account_scope_id
        self._generation_id = generation_id

        # Ensure this remains a table in the shared runtime database, including
        # when this adapter is the first runtime component opened in a fixture.
        SQLiteTestnetAccountStore(self._path)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS testnet_balance_observation_bodies (
                    schema_version TEXT NOT NULL,
                    account_scope_id TEXT NOT NULL,
                    generation_id TEXT NOT NULL,
                    balance_body_sha256 TEXT NOT NULL,
                    balance_body_json TEXT NOT NULL,
                    PRIMARY KEY (account_scope_id, generation_id, balance_body_sha256)
                )"""
            )
            connection.execute(
                f"""CREATE TABLE IF NOT EXISTS {_TABLE} (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    schema_version TEXT NOT NULL,
                    account_scope_id TEXT NOT NULL,
                    generation_id TEXT NOT NULL,
                    receipt_id TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    balance_body_sha256 TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    metadata_sha256 TEXT NOT NULL,
                    UNIQUE (account_scope_id, generation_id, receipt_id),
                    FOREIGN KEY (account_scope_id, generation_id, balance_body_sha256)
                        REFERENCES testnet_balance_observation_bodies
                            (account_scope_id, generation_id, balance_body_sha256)
                )"""
            )
            connection.execute(
                f"""CREATE INDEX IF NOT EXISTS ix_{_TABLE}_scope_sequence
                    ON {_TABLE} (account_scope_id, generation_id, sequence)"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS testnet_balance_observation_stats (
                    account_scope_id TEXT NOT NULL,
                    generation_id TEXT NOT NULL,
                    observation_count INTEGER NOT NULL CHECK (observation_count >= 0),
                    distinct_balance_body_count INTEGER NOT NULL
                        CHECK (distinct_balance_body_count >= 0),
                    balance_body_bytes INTEGER NOT NULL CHECK (balance_body_bytes >= 0),
                    metadata_bytes INTEGER NOT NULL CHECK (metadata_bytes >= 0),
                    PRIMARY KEY (account_scope_id, generation_id)
                )"""
            )
            connection.execute(
                """INSERT INTO testnet_balance_observation_stats VALUES (?, ?, 0, 0, 0, 0)
                    ON CONFLICT(account_scope_id, generation_id) DO NOTHING""",
                (self._account_scope_id, self._generation_id),
            )
            for table, label in (
                ("testnet_balance_observation_bodies", "body"),
                (_TABLE, "receipt"),
            ):
                for operation in ("UPDATE", "DELETE"):
                    trigger = f"trg_{table}_immutable_{operation.lower()}"
                    connection.execute(
                        f"""CREATE TRIGGER IF NOT EXISTS {trigger}
                            BEFORE {operation} ON {table}
                            BEGIN SELECT RAISE(ABORT, 'Testnet observation {label} is immutable'); END"""
                    )
            columns = tuple(row[1] for row in connection.execute(f"PRAGMA table_info({_TABLE})"))
            if columns != (
                "sequence",
                "schema_version",
                "account_scope_id",
                "generation_id",
                "receipt_id",
                "received_at",
                "balance_body_sha256",
                "metadata_json",
                "metadata_sha256",
            ):
                raise ValueError("incompatible Testnet observation store schema")
            body_columns = tuple(
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(testnet_balance_observation_bodies)"
                )
            )
            if body_columns != (
                "schema_version",
                "account_scope_id",
                "generation_id",
                "balance_body_sha256",
                "balance_body_json",
            ):
                raise ValueError("incompatible Testnet observation body schema")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=30)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def append_balance_snapshot(
        self,
        *,
        receipt_id: str,
        received_at: str,
        balance_body: Mapping[str, object],
        metadata: Mapping[str, object] | None = None,
    ) -> TestnetBalanceObservation:
        """Append one immutable observation; exact receipt retries are idempotent."""
        if (
            not isinstance(receipt_id, str)
            or not receipt_id
            or len(receipt_id) > _MAX_RECEIPT_ID_LENGTH
        ):
            raise ValueError("observation receipt identity is required")
        _validate_received_at(received_at)
        _validate_balance_body(balance_body)
        body_json, body_hash = _canonical_json_and_hash(balance_body)
        metadata_value = dict(metadata or {})
        if not all(isinstance(key, str) for key in metadata_value):
            raise ValueError("observation metadata keys must be strings")
        _validate_metadata(metadata_value)
        metadata_json, metadata_hash = _canonical_json_and_hash(metadata_value)
        if len(body_json.encode("utf-8")) > _MAX_BALANCE_BODY_BYTES:
            raise ValueError("balance observation body exceeds its storage bound")
        if len(metadata_json.encode("utf-8")) > _MAX_METADATA_BYTES:
            raise ValueError("balance observation metadata exceeds its storage bound")

        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            body_cursor = connection.execute(
                """INSERT INTO testnet_balance_observation_bodies (
                    schema_version, account_scope_id, generation_id,
                    balance_body_sha256, balance_body_json
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account_scope_id, generation_id, balance_body_sha256)
                    DO NOTHING""",
                (
                    _SCHEMA_VERSION,
                    self._account_scope_id,
                    self._generation_id,
                    body_hash,
                    body_json,
                ),
            )
            body_inserted = body_cursor.rowcount == 1
            if not body_inserted:
                stored_body = connection.execute(
                    """SELECT balance_body_json FROM testnet_balance_observation_bodies
                        WHERE account_scope_id=? AND generation_id=?
                        AND balance_body_sha256=?""",
                    (self._account_scope_id, self._generation_id, body_hash),
                ).fetchone()
                if stored_body != (body_json,):
                    raise ValueError("balance body SHA-256 collision or stored content mismatch")
            receipt_cursor = connection.execute(
                f"""INSERT INTO {_TABLE} (
                    schema_version, account_scope_id, generation_id, receipt_id,
                    received_at, balance_body_sha256, metadata_json, metadata_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_scope_id, generation_id, receipt_id) DO NOTHING""",
                (
                    _SCHEMA_VERSION,
                    self._account_scope_id,
                    self._generation_id,
                    receipt_id,
                    received_at,
                    body_hash,
                    metadata_json,
                    metadata_hash,
                ),
            )
            if receipt_cursor.rowcount == 1:
                connection.execute(
                    """UPDATE testnet_balance_observation_stats SET
                        observation_count = observation_count + 1,
                        distinct_balance_body_count = distinct_balance_body_count + ?,
                        balance_body_bytes = balance_body_bytes + ?,
                        metadata_bytes = metadata_bytes + ?
                        WHERE account_scope_id=? AND generation_id=?""",
                    (
                        int(body_inserted),
                        len(body_json.encode("utf-8")) if body_inserted else 0,
                        len(metadata_json.encode("utf-8")),
                        self._account_scope_id,
                        self._generation_id,
                    ),
                )
            else:
                receipt = connection.execute(
                    f"""SELECT schema_version, received_at, balance_body_sha256,
                        metadata_json, metadata_sha256 FROM {_TABLE}
                        WHERE account_scope_id=? AND generation_id=? AND receipt_id=?""",
                    (self._account_scope_id, self._generation_id, receipt_id),
                ).fetchone()
                if receipt != (
                    _SCHEMA_VERSION,
                    received_at,
                    body_hash,
                    metadata_json,
                    metadata_hash,
                ):
                    raise ValueError(
                        "observation receipt identity was reused with different content"
                    )
        return TestnetBalanceObservation(
            _SCHEMA_VERSION,
            self._account_scope_id,
            self._generation_id,
            receipt_id,
            received_at,
            body_json,
            body_hash,
            metadata_json,
            metadata_hash,
        )

    def read_balance_snapshots(self) -> tuple[TestnetBalanceObservation, ...]:
        return tuple(self.iter_balance_snapshots())

    def iter_balance_snapshots(self) -> Iterator[TestnetBalanceObservation]:
        """Stream verified receipts in append order using bounded memory.

        Balance bodies are content addressed. A small LRU avoids rehashing and
        revalidating repeated bodies while bounding memory for long sessions;
        every receipt's metadata and identity are still validated independently.
        """
        connection = self._connect()
        validated_bodies: OrderedDict[str, str] = OrderedDict()
        validated_body_bytes = 0
        try:
            cursor = connection.execute(
                f"""SELECT receipt.schema_version, receipt.account_scope_id,
                    receipt.generation_id, receipt.receipt_id, receipt.received_at,
                    body.balance_body_json, receipt.balance_body_sha256,
                    receipt.metadata_json, receipt.metadata_sha256
                    FROM {_TABLE} AS receipt JOIN testnet_balance_observation_bodies AS body
                    USING (account_scope_id, generation_id, balance_body_sha256)
                    WHERE receipt.account_scope_id=? AND receipt.generation_id=?
                    ORDER BY receipt.sequence""",
                (self._account_scope_id, self._generation_id),
            )
            while rows := cursor.fetchmany(_READ_BATCH_SIZE):
                for row in rows:
                    observation = TestnetBalanceObservation(*row)
                    if observation.schema_version != _SCHEMA_VERSION:
                        raise ValueError("stored Testnet observation schema does not match")
                    cached_body = validated_bodies.get(observation.balance_body_sha256)
                    if cached_body is None:
                        body_hash = hashlib.sha256(
                            observation.balance_body_json.encode("utf-8")
                        ).hexdigest()
                        if body_hash != observation.balance_body_sha256:
                            raise ValueError("stored Testnet balance body hash does not match")
                        body = observation.balance_body
                        _validate_balance_body(body)
                        if _canonical_json_and_hash(body)[0] != observation.balance_body_json:
                            raise ValueError("stored Testnet balance body is not canonical JSON")
                        body_size = len(observation.balance_body_json.encode("utf-8"))
                        if body_size <= _VALIDATED_BODY_CACHE_BYTES:
                            while validated_body_bytes + body_size > _VALIDATED_BODY_CACHE_BYTES:
                                _, evicted = validated_bodies.popitem(last=False)
                                validated_body_bytes -= len(evicted.encode("utf-8"))
                            validated_bodies[observation.balance_body_sha256] = (
                                observation.balance_body_json
                            )
                            validated_body_bytes += body_size
                    else:
                        if cached_body != observation.balance_body_json:
                            raise ValueError("stored Testnet balance body hash collision detected")
                        validated_bodies.move_to_end(observation.balance_body_sha256)

                    if (
                        hashlib.sha256(observation.metadata_json.encode("utf-8")).hexdigest()
                        != observation.metadata_sha256
                    ):
                        raise ValueError("stored Testnet observation metadata hash does not match")
                    _validate_received_at(observation.received_at)
                    metadata = observation.metadata
                    _validate_metadata(metadata)
                    if _canonical_json_and_hash(metadata)[0] != observation.metadata_json:
                        raise ValueError(
                            "stored Testnet observation metadata is not canonical JSON"
                        )
                    yield observation
        finally:
            connection.close()

    def stats(self) -> TestnetObservationStoreStats:
        with closing(self._connect()) as connection:
            row = connection.execute(
                """SELECT observation_count, distinct_balance_body_count,
                    balance_body_bytes, metadata_bytes
                    FROM testnet_balance_observation_stats
                    WHERE account_scope_id=? AND generation_id=?""",
                (self._account_scope_id, self._generation_id),
            ).fetchone()
        return TestnetObservationStoreStats(int(row[0]), int(row[1]), int(row[2]), int(row[3]))


def _canonical_json_and_hash(value: Mapping[str, object]) -> tuple[str, str]:
    try:
        encoded = json.dumps(
            value,
            separators=(",", ":"),
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise ValueError("observation payload must contain finite JSON values") from error
    return encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _validate_received_at(value: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError("observation receipt timestamp is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("observation receipt timestamp must be ISO-8601") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("observation receipt timestamp must include a timezone")


def _validate_balance_body(body: Mapping[str, object]) -> None:
    if not isinstance(body, Mapping) or set(body) != {"balances"}:
        raise ValueError("balance body must contain only the balances field")
    balances = body["balances"]
    if not isinstance(balances, list):
        raise ValueError("balance body balances must be a list")
    assets: set[str] = set()
    amounts: set[str] = set()
    for row in balances:
        if not isinstance(row, Mapping) or set(row) != {"asset", "free", "locked"}:
            raise ValueError("each balance must contain asset, free, and locked")
        asset, free, locked = row["asset"], row["free"], row["locked"]
        if not isinstance(asset, str) or not asset or asset in assets:
            raise ValueError("balance assets must be non-empty and unique")
        if not isinstance(free, str) or not isinstance(locked, str):
            raise ValueError("balance amounts must be exact decimal strings")
        assets.add(asset)
        amounts.add(free)
        amounts.add(locked)
    for amount in amounts:
        try:
            parsed = Decimal(amount)
        except InvalidOperation as error:
            raise ValueError("balance amounts must be finite non-negative decimals") from error
        if not parsed.is_finite() or parsed < 0:
            raise ValueError("balance amounts must be finite non-negative decimals")


def _validate_metadata(metadata: Mapping[str, object]) -> None:
    allowed = {
        "kind",
        "source_channel",
        "venue_update_time",
        "exchange_received_at",
        "source_payload_sha256",
        "commission_rates_json",
        "account_permissions_json",
    }
    if set(metadata) - allowed:
        raise ValueError("observation metadata contains unsupported or sensitive fields")
    for key in ("kind", "source_channel", "venue_update_time", "exchange_received_at"):
        value = metadata.get(key)
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"observation metadata {key} must be a non-empty string")
    source_hash = metadata.get("source_payload_sha256")
    if source_hash is not None and (
        not isinstance(source_hash, str)
        or len(source_hash) != 64
        or any(character not in "0123456789abcdef" for character in source_hash)
    ):
        raise ValueError("observation source payload hash must be lowercase SHA-256 hex")
    for key in ("commission_rates_json", "account_permissions_json"):
        value = metadata.get(key)
        if value is not None:
            if not isinstance(value, str) or not value:
                raise ValueError(f"observation metadata {key} must be canonical JSON text")
            try:
                parsed = json.loads(value)
                canonical = json.dumps(
                    parsed,
                    separators=(",", ":"),
                    sort_keys=True,
                    ensure_ascii=False,
                    allow_nan=False,
                )
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"observation metadata {key} must be canonical JSON text"
                ) from error
            if canonical != value:
                raise ValueError(f"observation metadata {key} must be canonical JSON text")
