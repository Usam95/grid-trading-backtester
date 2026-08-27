"""Export the authoritative FastAPI schema consumed by the typed Studio."""

from __future__ import annotations

import json
from pathlib import Path

from backend.app import app


ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = (
    ROOT / "gridlab-studio" / "frontend-typed" / "openapi.json",
    ROOT / "gridlab-studio" / "frontend-research-v2" / "openapi.json",
)


def main() -> None:
    document = json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n"
    for output in OUTPUTS:
        output.write_text(document, encoding="utf-8")
        print(f"Exported {output.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
