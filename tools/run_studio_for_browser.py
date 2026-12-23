"""Run the source Studio on a test port for browser-level verification."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import io
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

if TYPE_CHECKING:
    from gridlab.data.binance_catalog import ArchiveCoverage


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "gridlab" / "src"), str(ROOT / "gridlab-studio")]
os.environ.setdefault(
    "GRIDLAB_STUDIO_DATABASE",
    str(ROOT / "gridlab-studio" / ".studio" / "playwright.sqlite3"),
)


_DAY = date(2024, 12, 1)
_AS_OF = datetime(2024, 12, 2, tzinfo=timezone.utc)


class BrowserArchive:
    """Local source bytes only. The canonical synchronizer owns all admission evidence."""

    production_url = "https://data-api.binance.vision/api/v3/exchangeInfo"

    def __init__(self) -> None:
        from gridlab.data.binance_panel import FROZEN_EUR_SYMBOLS

        self.symbols = FROZEN_EUR_SYMBOLS
        self.payloads = {
            f"{symbol}-1m-{_DAY}.zip": self._daily_zip(symbol, 100 + index)
            for index, symbol in enumerate(self.symbols)
        }

    @staticmethod
    def _daily_zip(symbol: str, price: int) -> bytes:
        start = int(_AS_OF.timestamp()) * 1000 - 86_400_000
        rows = []
        for minute in range(1440):
            opened = start + minute * 60_000
            rows.append(
                f"{opened},{price},{price + 1},{price - 1},{price}.5,2,"
                f"{opened + 59999},{2 * price + 1},2,1,{price}.5,0\n"
            )
        data = io.BytesIO()
        with ZipFile(data, "w") as archive:
            # ZipInfo's fixed timestamp keeps source checksums reproducible.
            entry = ZipInfo(f"{symbol}-1m-{_DAY}.csv")
            archive.writestr(entry, "".join(rows), compress_type=ZIP_DEFLATED)
        return data.getvalue()

    def production_exchange_info(self) -> dict[str, object]:
        return {
            "timezone": "UTC",
            "serverTime": int(_AS_OF.timestamp()) * 1000,
            "symbols": [
                {
                    "symbol": symbol,
                    "status": "TRADING",
                    "baseAsset": symbol.removesuffix("EUR"),
                    "quoteAsset": "EUR",
                    "isSpotTradingAllowed": True,
                    "orderTypes": ["LIMIT", "LIMIT_MAKER", "MARKET"],
                }
                for symbol in self.symbols
            ],
        }

    def archive_coverage(self, symbol: str, as_of: date) -> ArchiveCoverage:
        from gridlab.data.binance_catalog import ArchiveCoverage

        return ArchiveCoverage(
            _DAY, _DAY, ("1m",), (), (f"fixture://browser/{symbol}",)
        )

    def download(self, url: str) -> bytes:
        return self.payloads[url.rsplit("/", 1)[-1]]

    def content_length(self, url: str) -> int:
        return len(self.download(url))

    def checksum(self, url: str) -> str:
        return hashlib.sha256(self.download(url.removesuffix(".CHECKSUM"))).hexdigest()


def _offline_report(directory: Path) -> None:
    """Keep the operations server independent of the operator's database and spool."""
    import io
    import json
    from dataclasses import asdict

    import pyarrow as pa
    import pyarrow.parquet as pq
    from gridlab.runtime.evidence_archive import EvidenceBundleDependency, EvidenceRetentionClass

    evidence = directory / "runtime-evidence"
    objects = evidence / "objects"
    objects.mkdir(parents=True)
    output = io.BytesIO()
    pq.write_table(pa.table({"sequence": [1, 2], "price": ["1.01", "1.02"]}), output)
    parquet = output.getvalue()
    digest = hashlib.sha256(parquet).hexdigest()
    (objects / (digest + ".parquet")).write_bytes(parquet)
    dependency = EvidenceBundleDependency(
        schema_version="evidence-bundle-dependency/v1", content_identity="sha256:" + digest,
        schema_identity="browser-fixture/v1", byte_length=len(parquet), checksum_sha256=digest,
        source_authority="browser-fixture-journal",
        retention_class=EvidenceRetentionClass.SYSTEM_LIFE_AUTHORITATIVE,
        hold_status="clear", causal_complete=True, materialized=True,
    )
    recipe = dict(
        id="browser-recipe", bundle_kind="fixture", source_authority="browser-fixture-journal",
        created_at="2026-01-01T00:00:00+00:00", completeness="complete",
        dependencies=[asdict(dependency)],
    )
    (evidence / "recipes.json").write_text(json.dumps([recipe]), encoding="utf-8")
    os.environ["GRIDLAB_EVIDENCE_CATALOGUE"] = str(evidence / "catalogue.json")
    fixture = ROOT / "gridlab-studio" / "tests" / "testnet_report_browser_fixture.py"
    result = subprocess.run(
        [sys.executable, "-B", str(fixture), "--directory", str(directory)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    metadata = dict(line.split("=", 1) for line in result.stdout.splitlines())
    for key in (
        "GRIDLAB_TESTNET_REPORT_ACCOUNT_ID",
        "GRIDLAB_TESTNET_REPORT_ACCOUNT_SCOPE_ID",
    ):
        if not metadata.get(key):
            raise RuntimeError("Missing offline Testnet report identity")
        os.environ[key] = metadata[key]
    os.environ["GRIDLAB_TESTNET_REPORT_SPOOL_DIR"] = str(directory / "spool")
    os.environ["GRIDLAB_TESTNET_REPORT_READER_DIR"] = str(directory / "reader")
    os.environ["GRIDLAB_STUDIO_DATABASE"] = str(directory / "studio.sqlite3")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--offline-testnet-report", action="store_true")
    args = parser.parse_args()

    import uvicorn
    from gridlab.data.binance_panel import synchronize_synchronized_production_archive

    with (
        TemporaryDirectory(prefix="gridlab-browser-archive-") as directory,
        TemporaryDirectory(prefix="gridlab-browser-report-") as report_directory,
    ):
        if args.offline_testnet_report:
            _offline_report(Path(report_directory))
        os.environ["GRIDLAB_STUDIO_PRODUCTION_ARCHIVE"] = directory
        source = BrowserArchive()
        status = synchronize_synchronized_production_archive(
            source,
            source,
            Path(directory),
            retrieved_at=_AS_OF,
            max_workers=1,
        )
        if status["status"] != "ready":
            raise RuntimeError(
                f"Browser archive admission failed: {status['blocking_reasons']}"
            )
        # Refreshes from this fixture server must also stay offline.
        with (
            patch("backend.service.OfficialBinanceCatalogClient", return_value=source),
            patch("backend.service.OfficialBinanceArchiveClient", return_value=source),
        ):
            uvicorn.run("backend.app:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
