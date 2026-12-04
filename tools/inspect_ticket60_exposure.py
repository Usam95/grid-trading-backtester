"""Draft or explicitly register a reviewed Ticket60 performance inventory."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "gridlab-studio"))
sys.path.insert(0, str(REPO / "gridlab" / "src"))

from backend.research_performance_exposure_inventory import (  # noqa: E402
    enumerate_performance_exposure_inventory,
    validate_exposure_scope,
)
from backend.studio_runs import SqliteStudioRunStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", required=True, type=Path, help="existing Studio SQLite database"
    )
    parser.add_argument("--project", required=True)
    parser.add_argument("--family", required=True)
    parser.add_argument("--reviewed-manifest", type=Path)
    parser.add_argument(
        "--register",
        action="store_true",
        help="register only a complete reviewed inventory",
    )
    args = parser.parse_args()
    if not args.database.is_file():
        parser.error("database must already exist; this tool does not create one")
    if args.register and not args.reviewed_manifest:
        parser.error("--register requires --reviewed-manifest")
    manifest = None
    if args.reviewed_manifest:
        manifest = json.loads(args.reviewed_manifest.read_text(encoding="utf-8"))
    store = SqliteStudioRunStore(args.database)
    try:
        scope_valid, scope_error = validate_exposure_scope(
            store, args.project, args.family
        )
        if not scope_valid:
            parser.error(
                scope_error or "project and family scope could not be verified"
            )
        draft = enumerate_performance_exposure_inventory(
            store,
            project_id=args.project,
            family_identity=args.family,
            reviewed_manifest=manifest,
        )
        output = draft.as_json()
        output["complete"] = draft.complete
        if args.register:
            if draft.complete:
                ledger = draft.register(store._connection)
                output["registered"] = True
                output["coverage_proof"] = (
                    ledger.coverage_proof.identity if ledger.coverage_proof else None
                )
            else:
                output["registered"] = False
                output["registration_blockers"] = list(draft.review_issues)
        else:
            output["registered"] = False
            output["note"] = (
                "Draft mode does not register coverage; Studio store initialization may migrate or backfill caches."
            )
        print(json.dumps(output, indent=2, sort_keys=True))
        return 0 if (not args.register or draft.complete) else 2
    finally:
        store._connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
