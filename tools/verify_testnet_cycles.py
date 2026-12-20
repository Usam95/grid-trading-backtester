"""Exercise 100 complete pairs under the unmodified per-campaign placement cap."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
from decimal import Decimal
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "gridlab/src"), str(ROOT / "gridlab/tests")]

from test_stage_b_lifecycle import (  # noqa: E402
    CampaignApplication,
    FixtureVenue,
    _small_manifest,
    run_campaign,
)


class CycleVenue(FixtureVenue):
    def drain_private(self):
        if len(self.trades) >= 80:
            return ()
        for row in self.orders.values():
            if row["symbol"] == "ETHUSDT" and row["status"] in {
                "NEW",
                "PARTIALLY_FILLED",
            }:
                frame = self.fill(row)
                return frame, frame
        return ()


class AuditedApplication(CampaignApplication):
    def poll_private(self):
        super().poll_private()
        trades = self.io.trades
        if not trades or len(trades) == getattr(self, "checked", 0):
            return
        projection = self.runner.admission.allocation_projection(
            self.campaign_id,
            self.runner.generation_id,
            "eth-a",
        )
        base, quote = Decimal(0), Decimal("60")
        for trade in trades:
            sign = 1 if trade["isBuyer"] else -1
            base += sign * Decimal(trade["qty"])
            quote -= sign * Decimal(trade["qty"]) * Decimal(trade["price"]) + Decimal(
                "0.001"
            )
        assert len(projection.fills) == len(trades)
        assert len({fill.fill_id for fill in projection.fills}) == len(trades)
        assert projection.balance("ETH") == base >= 0
        assert projection.balance("USDT") == quote >= 0
        assert len(projection.completed_cycles) == len(trades) // 4
        self.checked = len(trades)


def run(directory: Path, episode: int):
    manifest = _small_manifest()
    io = CycleVenue(manifest, directory)
    start = time.monotonic()
    clean = run_campaign(
        stage="stage-a",
        manifest=manifest,
        campaign_id=f"cycles-{episode}",
        directory=directory,
        seconds=12,
        source_revision="1" * 40,
        io=io,
        power_guard=nullcontext(),
        lock_root=directory.parent / "authority",
        application_factory=lambda *args: AuditedApplication(
            *args,
            monotonic=lambda: io.seconds,
            sleep=io.sleep,
        ),
    )
    status = json.loads((directory / "status.json").read_text())
    assert clean, (status.get("reason"), status.get("detail"), len(io.trades))
    terminal = json.loads((directory / "financial-terminal.json").read_text())
    grid = next(item for item in terminal["grids"] if item["symbol"] == "ETHUSDT")
    orders = [order for order in io.placement_params if order["symbol"] == "ETHUSDT"]
    assert [order["side"] for order in orders] == ["BUY", "SELL"] * 20 + ["BUY"]
    assert len({order["newClientOrderId"] for order in orders}) == 41
    assert len(grid["fills"]) == len(io.trades) == 80
    assert len(grid["completed_cycles"]) == 20
    assert all(
        Decimal(item["reserved"]) == 0 for item in grid["balance_breakdown"].values()
    )
    assert not terminal["unexplained_native_differences"]
    assert status["reconciled"] and not status["order_authority"]
    return dict(
        episode=episode,
        cycles=20,
        authenticated_fixture_fills=80,
        duplicate_frames=80,
        eth_placements=41,
        balances=grid["balances"],
        wall_seconds=round(time.monotonic() - start, 3),
        database_bytes=(directory / "campaign.sqlite3").stat().st_size,
    )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("verification requires assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.output.open("x", encoding="utf-8") as results:
        for index in range(1, 6):
            with tempfile.TemporaryDirectory() as temp:
                result = run(Path(temp) / "campaign", index)
                print(json.dumps(result), file=results, flush=True)
                print(result, flush=True)
