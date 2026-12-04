"""Start an isolated Studio app with synthetic upstream adapters for Ticket 60."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT / "gridlab" / "src"), str(ROOT / "gridlab-studio")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    database = Path(tempfile.gettempdir()) / f"ticket60-browser-{os.getpid()}.sqlite3"
    os.environ["GRIDLAB_STUDIO_DATABASE"] = str(database)
    os.environ["GRIDLAB_HOLDOUT_DATABASE"] = str(
        Path(tempfile.gettempdir()) / f"ticket60-holdout-{os.getpid()}.sqlite3"
    )

    from ticket60_test_adapter import test_store_dependency  # noqa: PLC0415
    import uvicorn  # noqa: PLC0415
    from backend.app import app  # noqa: PLC0415

    # Importing the adapter installs test-only dependency/upstream replacements.
    if test_store_dependency is None:
        raise RuntimeError("Ticket 60 synthetic test adapter failed to initialize")
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
