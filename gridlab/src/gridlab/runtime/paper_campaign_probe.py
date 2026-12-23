"""Short production-public Engineering Paper diagnostics with local simulation only."""

import argparse
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path
import platform
import sys
import uuid

from gridlab.canonical._identity import content_identity
from gridlab.runtime import paper_launch as launch
from gridlab.runtime.paired_capture import capture_writer, verify_capture
from gridlab.runtime.paper_campaign_history import prepare_paper_campaign
from gridlab.runtime.paper_campaign_preflight import PaperCampaignBudgets
from gridlab.runtime.paper_campaign_runner import run_campaign


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--count", type=int, choices=(1, 2, 5), required=True)
    parser.add_argument("--confirm-local-paper", action="store_true", required=True)
    args = parser.parse_args()
    revision = launch._reproducible_revision(launch._repository_root(None))
    source = content_identity("engineering-paper-source-revision/v1", {"git_commit": revision})
    build = content_identity(
        "engineering-paper-build/v1",
        {
            "python_implementation": sys.implementation.name,
            "python_version": platform.python_version(),
            "platform": sys.platform,
        },
    )
    symbols = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")[: args.count]
    args.directory.mkdir(exist_ok=False)
    prepared = prepare_paper_campaign(
        "probe-" + uuid.uuid4().hex,
        {s: Decimal(75) for s in symbols},
        budgets=PaperCampaignBudgets(5, 4800, 40000, 256 * 1024 * 1024),
        duration_ms=90000,
    )
    launch._write_json_atomically(
        args.directory / "probe.json",
        {
            "revision": revision,
            "source": source,
            "build": build,
            "preview": prepared.preview.digest,
            "campaign": prepared.preview.campaign,
            "symbols": symbols,
            "duration_ms": 90000,
            "histories": {h.symbol: h.source_identity for h in prepared.histories},
        },
    )
    with ExitStack() as stack:
        writers = {
            s: stack.enter_context(
                capture_writer(
                    args.directory / s,
                    "production_public",
                    s,
                    hourly=True,
                    utc_clock=lambda: prepared.clock.now().value,
                )
            )
            for s in symbols
        }
        results = run_campaign(
            args.directory / "runtime",
            prepared,
            confirmation=prepared.preview.digest,
            source_identity=source,
            build_identity=build,
            recorder=lambda s, r: writers[s](r),
        )
    for symbol, result in results.items():
        print(
            symbol,
            result.stop_reason,
            result.start_confirmed,
            result.paper_dispatches,
            result.records_seen,
            result.trade_freshness_pauses,
        )
        report = verify_capture(args.directory / symbol)
        print(report["counts"], report["issues"], report["public_coverage_complete"])


if __name__ == "__main__":
    main()
