"""Build, publish, download and compare credential-free Ticket 182 fixtures."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _digest(value):
    return (isinstance(value, str) and len(value) == 71 and value.startswith("sha256:")
            and all(char in "0123456789abcdef" for char in value[7:]))


def exercise_exports(*, paper_source: Path, testnet_source: Path, testnet_database: Path,
                     output: Path, testnet_build: str, budget_bytes: int = 64 * 1024**2) -> dict:
    """Export both stopped local fixtures and compare verified local downloads."""
    from gridlab.runtime.replay_bundle import build_bundle, inspect_bundle
    from gridlab.runtime.replay_storage import download, publish

    if not _digest(testnet_build):
        raise ValueError("Testnet build must be an explicit SHA256 release identity")
    paths = (Path(paper_source), Path(testnet_source), Path(testnet_database))
    if any(path.is_symlink() for path in paths):
        raise ValueError("fixture inputs cannot be links")
    if not paths[0].is_dir() or not paths[1].is_dir() or not paths[2].is_file():
        raise ValueError("both recorded source fixtures and the Testnet database are required")
    if type(budget_bytes) is not int or budget_bytes <= 0:
        raise ValueError("positive export storage budget required")
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise ValueError("fixture export output must be new")
    output.mkdir(parents=True, mode=0o700)
    store = output / "store"
    items = (
        ("paper", paths[0], "production_public", None, None),
        ("testnet", paths[1], "testnet", paths[2], testnet_build),
    )
    compared = {}
    for name, source, origin, database, build in items:
        source_bundle = output / (name + "-bundle")
        report = build_bundle(source, source_bundle, origin=origin, database=database,
                              build=build, budget_bytes=budget_bytes)
        source_report = inspect_bundle(source_bundle, expected=report["identity"])
        storage_identity = publish(source_bundle, store, budget_bytes=budget_bytes,
                                   validate=inspect_bundle)
        destination = output / (name + "-download")
        downloaded = download(store, storage_identity, destination, budget_bytes=budget_bytes,
                              validate=inspect_bundle)
        downloaded_report = inspect_bundle(downloaded, expected=report["identity"])
        if source_report != report or downloaded_report != source_report:
            raise ValueError(f"{name} replay download differs from its source bundle")
        if downloaded_report["origin"] != origin:
            raise ValueError(f"{name} replay download has the wrong origin")
        if any(path.name.endswith((".sqlite3", ".env")) for path in downloaded.rglob("*")):
            raise ValueError(f"{name} replay download contains a source database or environment file")
        compared[name] = {"origin": origin, "identity": report["identity"],
                          "storage_identity": storage_identity,
                          "symbols": sorted(report["symbols"]),
                          "holdings": report["holdings"],
                          "source_matches_download": True,
                          "complete": report["complete"]}
    if compared["paper"]["identity"] == compared["testnet"]["identity"]:
        raise ValueError("Paper and Testnet replay identities must remain distinct")
    return {"evidence_class": "offline-recorded-fixture-download-comparison",
            "qualification": False, "live_actions_enabled": False,
            "budget_bytes": budget_bytes, "bundles": compared}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paper-source", type=Path, required=True)
    parser.add_argument("--testnet-source", type=Path, required=True)
    parser.add_argument("--testnet-database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--testnet-build", required=True,
                        help="reviewed Testnet release identity (sha256:...)")
    parser.add_argument("--budget-bytes", type=int, default=64 * 1024**2)
    args = parser.parse_args(argv)
    result = exercise_exports(paper_source=args.paper_source,
                              testnet_source=args.testnet_source,
                              testnet_database=args.testnet_database,
                              output=args.output, testnet_build=args.testnet_build,
                              budget_bytes=args.budget_bytes)
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
