"""Keep deduplicated GET response bodies in private local custody for replay."""

from hashlib import sha256
import json
import sqlite3

_PATHS = {
    "/api/v3/" + endpoint
    for endpoint in (
        "order",
        "openOrders",
        "account",
        "myTrades",
        "exchangeInfo",
        "ticker/bookTicker",
    )
}


def _validate_keys(fields):
    restricted = {
        "apikey",
        "apisecret",
        "secret",
        "signature",
        "authorization",
        "password",
        "token",
        "listenkey",
        "cookie",
    }
    if any(key.lower().replace("-", "").replace("_", "") in restricted for key in fields):
        raise ValueError("credential fields refused in exchange evidence")
    return fields


def store_exit_receipts(db: sqlite3.Connection, receipts, bodies):
    """No request headers, URLs, credentials or signed query strings enter this table."""
    db.execute("""CREATE TABLE IF NOT EXISTS testnet_exit_response_bodies(
        digest TEXT PRIMARY KEY NOT NULL, payload BLOB NOT NULL)""")
    for record, raw in zip(receipts, bodies, strict=True):
        payload = raw.encode("utf-8") if isinstance(raw, str) else raw
        digest = sha256(payload).hexdigest()
        if not (
            record["method"] == "GET"
            and record["path"] in _PATHS
            and record["status_code"] == 200
            and digest == record["sha256"]
            and isinstance(json.loads(payload, object_hook=_validate_keys), (dict, list))
        ):
            raise ValueError("invalid private receipt body")
        db.execute(
            "INSERT OR IGNORE INTO testnet_exit_response_bodies VALUES(?,?)", (digest, payload)
        )
        if db.execute(
            "SELECT payload FROM testnet_exit_response_bodies WHERE digest=?", (digest,)
        ).fetchone() != (payload,):
            raise ValueError("stored private receipt hash mismatch")
