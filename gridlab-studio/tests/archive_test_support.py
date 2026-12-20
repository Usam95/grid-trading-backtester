"""Locate the real archive used by archive-backed Studio contract tests."""

import os
from pathlib import Path


PRODUCTION_ARCHIVE = Path(
    os.environ.get("GRIDLAB_TEST_PRODUCTION_ARCHIVE")
    or Path(__file__).resolve().parents[1] / ".studio" / "production-archive"
)
