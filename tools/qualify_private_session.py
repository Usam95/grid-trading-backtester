"""Offline private profile. Uses real opening, START and STOP without changing stage guards."""

from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
import json
from decimal import Decimal
from pathlib import Path
import sys
import time
from urllib.parse import parse_qs

import verify_testnet_nominal as n
from gridlab.runtime.testnet_observation import _hold_host_awake
from test_ticket164_testnet_transport import execution_report, response, rest_trade

import hashlib
import queue
from threading import Event
from unittest.mock import patch
from types import SimpleNamespace
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignPrivatePump
from gridlab.runtime.testnet_user_stream import TestnetUserDataStreamSupervisor
from benchmark_testnet_campaign_scale import _PeakRssSampler


class Venue(n.CurrentClockFixtureVenue):
    def __init__(self, manifest, directory):
        self.positions = {}
        self.replay = []
        self.bursts = []
        self.next_repeat = 0
        self.started = None
        super().__init__(manifest, directory)
        for grid in self.grids.values():
            if grid.profile.symbol not in ("ETHUSDT", "BTCUSDT"):
                grid.rules = n.replace(
                    grid.rules,
                    evidence=n.replace(
                        grid.rules.evidence,
                        minimum_price=n.ExactDecimal.parse("0.10", kind="price"),
                    ),
                )
                grid.proposal_inputs = self._market_inputs(grid.profile, grid.rules)
        self.quote_total = Decimal("700")
        self.account_evidence = self.rest.account()

    def request(self, method, path, *, query="", **kwargs):
        if path == "/api/v3/exchangeInfo":
            symbol = parse_qs(query)["symbol"][0]
            rules = next(
                grid.rules.evidence
                for grid in self.grids.values()
                if grid.profile.symbol == symbol
            )
            return response(
                200,
                {
                    "symbols": [
                        {
                            "symbol": symbol,
                            "status": "TRADING",
                            "isSpotTradingAllowed": True,
                            "permissions": ["SPOT"],
                            "orderTypes": ["LIMIT_MAKER"],
                            "filters": [
                                dict(
                                    filterType="PRICE_FILTER",
                                    tickSize=str(rules.tick_size.decimal),
                                    minPrice=str(rules.minimum_price.decimal),
                                    maxPrice="0",
                                ),
                                dict(
                                    filterType="LOT_SIZE",
                                    stepSize=str(rules.step_size.decimal),
                                    minQty=str(rules.minimum_quantity.decimal),
                                    maxQty="0",
                                ),
                                dict(filterType="MIN_NOTIONAL", minNotional="5"),
                                dict(filterType="MAX_NUM_ORDERS", maxNumOrders=100),
                            ],
                        }
                    ]
                },
            )
        result = super().request(method, path, query=query, **kwargs)
        if path == "/api/v3/account":
            body = result.json_body
            for symbol, quantity in self.positions.items():
                asset = symbol.removesuffix("USDT")
                locked = sum(
                    (
                        Decimal(r["origQty"])
                        for r in self.orders.values()
                        if r["side"] == "SELL"
                        and r["symbol"] == symbol
                        and r["status"] == "NEW"
                    ),
                    Decimal(0),
                )
                row = next((b for b in body["balances"] if b["asset"] == asset), None)
                if row is None:
                    row = dict(asset=asset, free="0", locked="0")
                    body["balances"].append(row)
                row.update(
                    free=str(Decimal(row["free"]) + quantity - locked),
                    locked=str(locked),
                )
            return response(200, body)
        return result

    def drain_private(self):
        if self.started is None:
            return super().drain_private()
        elapsed = time.monotonic() - self.started
        phase = sum(elapsed >= t for t in (30, 1830, 2730))
        if phase <= len(self.bursts):
            if self.replay and elapsed >= self.next_repeat and elapsed < 3600:
                self.next_repeat = elapsed + (30 if phase == 1 else 15)
                return tuple(self.replay)
            return super().drain_private()
        self.next_repeat = elapsed + (30 if phase == 1 else 15)
        rows = [
            r
            for r in self.orders.values()
            if r["side"] == "BUY" and r["status"] in {"NEW", "PARTIALLY_FILLED"}
        ]
        assert len(rows) == 5
        frames = []
        for row in rows:
            symbol = row["symbol"]
            price = Decimal(row["price"])
            step = next(
                g.rules.evidence.step_size.decimal
                for g in self.grids.values()
                if g.profile.symbol == symbol
            )
            total = Decimal(row["origQty"])
            part = total // (8 * step) * step
            assert part > 0
            cumulative = Decimal(row["executedQty"])
            for i in range((1, 2, 5)[phase - 1]):
                qty = total - cumulative if phase == 3 and i == 4 else part
                cumulative += qty
                trade = len(self.trades) + 1
                stamp = int(self.clock().value.timestamp() * 1000)
                state = "FILLED" if phase == 3 and i == 4 else "PARTIALLY_FILLED"
                row.update(
                    status=state,
                    executedQty=str(cumulative),
                    cummulativeQuoteQty=format(cumulative * price, "f"),
                    updateTime=stamp,
                )
                self.positions[symbol] = cumulative
                self.quote_total -= price * qty
                self.trades.append(
                    rest_trade(
                        id=trade,
                        symbol=symbol,
                        orderId=row["orderId"],
                        time=stamp,
                        price=row["price"],
                        qty=str(qty),
                        quoteQty=format(price * qty, "f"),
                        commission="0",
                        commissionAsset="USDT",
                        isBuyer=True,
                    )
                )
                event = execution_report(
                    E=stamp,
                    T=stamp,
                    s=symbol,
                    c=row["clientOrderId"],
                    S="BUY",
                    X=state,
                    i=row["orderId"],
                    t=trade,
                    I=8000 + trade,
                    q=row["origQty"],
                    p=row["price"],
                    l=str(qty),
                    z=str(cumulative),
                    L=row["price"],
                    n="0",
                    N="USDT",
                    Z=format(cumulative * price, "f"),
                    Y=format(price * qty, "f"),
                )
                message = {"event": event}
                frames.append(
                    n.TestnetUserDataFrame(
                        json.dumps(message), message, event, 1, self.clock()
                    )
                )
        self.replay = frames
        self.bursts.append((elapsed, len(frames)))
        print("distinct burst", self.bursts[-1], flush=True)
        return frames


def digest():
    value = hashlib.sha256(n._input_digest().encode())
    for path in [
        Path(__file__),
        Path(n.__file__).with_name("benchmark_testnet_campaign_scale.py"),
        *sorted(
            (n.STAGE_ROOT / "gridlab/examples/testnet-multi-grid/supervised").glob(
                "*.json"
            )
        ),
    ]:
        value.update(path.read_bytes())
    return value.hexdigest()


class PumpVenue(Venue):
    def __init__(self, manifest, directory):
        super().__init__(manifest, directory)
        self.feed: queue.Queue[
            list[n.TestnetUserDataFrame] | tuple[n.TestnetUserDataFrame, ...] | None
        ] = queue.Queue(maxsize=1)
        self.released = Event()
        self.offered = 0
        self.delivered = 0
        self.timings = []
        self.pump = None

    def frames(self):
        while True:
            batch = self.feed.get()
            if batch is None:
                return
            yield from batch
            self.released.set()

    def drain_private(self):
        frames = super().drain_private()
        if not frames:
            return ()
        if self.pump is None:
            self.pump = TestnetCampaignPrivatePump(
                credential=self.credential,
                rest=self.rest,
                clock=self.clock,
                symbols=tuple(g.profile.symbol for g in self.grids.values()),
                trade_cursors={g.profile.symbol: -1 for g in self.grids.values()},
                client_factory=lambda _: SimpleNamespace(),
            )
        self.released.clear()
        started = time.perf_counter()
        self.feed.put(frames, timeout=1)
        if not self.released.wait(3):
            raise TimeoutError("private fixture queue stalled")
        received = self.pump.drain()
        if tuple(frames) != received:
            raise RuntimeError("private fixture handoff mismatch")
        if len(frames) > 1:
            self.timings.append([len(frames), (time.perf_counter() - started) * 1000])
            self._private_seen = self.clock()
        self.offered += len(frames)
        self.delivered += len(received)
        return received

    def finish_source(self):
        if self.pump is not None:
            self.feed.put(None, timeout=2)
            self.pump.close()


def source_revision():
    revision = n._git_revision()
    archive = Path(__file__).resolve().parents[1] / "source.tar"
    if archive.is_file():
        import tarfile

        with tarfile.open(archive, "r:") as source:
            if source.pax_headers.get("comment") != revision:
                raise RuntimeError("archive revision does not match launch revision")
    return revision


@contextmanager
def offline_power_guard(operator_managed_power):
    """Leave host settings untouched on operator-managed Linux test hosts."""
    if sys.platform != "linux" or not operator_managed_power:
        with _hold_host_awake(operator_managed_power=operator_managed_power):
            yield
        return
    # Linux CLOCK_BOOTTIME includes suspend. A suspended host cannot certify
    # an uninterrupted interval, even if its monotonic timer later catches up.
    before = time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
    yield
    after = time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
    if abs(after - before) > 0.1:
        raise RuntimeError("suspend detected during offline qualification")


def run(root, seconds, *, operator_managed_power=False):
    if seconds != 7200:
        raise ValueError("the private profile requires a two-hour window")
    revision = source_revision()
    root.mkdir()
    with offline_power_guard(operator_managed_power):
        prerequisite = n.execute(
            seconds=60, output=root / "opening.json", work_root=root / "fixture"
        )
        if not prerequisite["nominal_runtime_checks_passed"]:
            raise RuntimeError("Stage A failed")
        print("Stage A passed", flush=True)
        directory = root / "five"
        manifest = n.load_testnet_account_manifest(
            n.STAGE_ROOT
            / "gridlab/examples/testnet-multi-grid/supervised/stage-b.json",
            executable_campaign=True,
        )
        io = PumpVenue(manifest, directory)
        inputs = digest()

        class Owner(n.CampaignApplication):
            def run_active(self, *args):
                io.started = time.monotonic()
                return super().run_active(*args)

            def poll(self):
                super().poll()
                if io.started and time.monotonic() - io.started >= seconds:
                    self.runner.admission.request_stop(
                        grid_id=None, requested_at=io.clock()
                    )

        with (
            patch.object(TestnetUserDataStreamSupervisor, "frames", io.frames),
            _PeakRssSampler() as sampler,
        ):
            try:
                n.run_campaign(
                    stage="stage-b",
                    manifest=manifest,
                    campaign_id="private-" + n.uuid4().hex,
                    directory=directory,
                    seconds=21600,
                    source_revision=revision,
                    io=io,
                    power_guard=nullcontext(),  # outer offline guard covers both stages
                    lock_root=root / "fixture/authority",
                    application_factory=lambda *args: Owner(
                        *args, monotonic=time.monotonic, sleep=io.sleep
                    ),
                )
            finally:
                io.finish_source()
        status = json.loads((directory / "status.json").read_text())
        terminal = json.loads((directory / "financial-terminal.json").read_text())
        checks = {}
        for grid in terminal["grids"]:
            symbol = grid["symbol"]
            prices = [
                Decimal(t["quoteQty"]) for t in io.trades if t["symbol"] == symbol
            ]
            qty = sum(Decimal(t["qty"]) for t in io.trades if t["symbol"] == symbol)
            allocated = next(
                p.allocated_quote.decimal for p in manifest.grids if p.symbol == symbol
            )
            checks[symbol] = qty == Decimal(
                grid["balances"][symbol.removesuffix("USDT")]
            ) and allocated - sum(prices) == Decimal(grid["balances"]["USDT"])
        report = dict(
            revision=revision,
            stable_inputs=inputs == digest(),
            digest=inputs,
            offered=io.offered,
            delivered=io.delivered,
            handoff_ms=io.timings,
            peak_rss_bytes=sampler.peak,
            bursts=io.bursts,
            checks=checks,
            state=status.get("state"),
            reason=status.get("reason"),
            authority=status.get("order_authority"),
            executions=len(terminal["executions"]),
            placement_count=len(io.placement_params),
            cancellations=len(io.cancel_params),
        )
        (root / "outcome.json").write_text(json.dumps(report, indent=2))
        print({k: v for k, v in report.items() if k != "handoff_ms"}, flush=True)
        marker = final_checkpoint(directory)
        score = marker["readiness"]["intersection"]
        print(score, flush=True)
        if not (
            all(
                (directory / f"readiness.checkpoint-{i:05d}.json").is_file()
                for i in range(300, 7201, 300)
            )
            and seconds == 7200
            and report["reason"] == "account_stop"
            and sampler.peak <= 512 * 1024**2
            and 0 < io.offered == io.delivered
            and score["unknown"] == 0
            and score["ready"] >= 7128
            and marker["write_failures"] == 0
            and marker["monitor_error"] is None
            and 0 < sampler.peak
            and status["reconciled"] is True
            and not status.get("stop_publication_failed")
            and not terminal["unexplained_native_differences"]
            and not terminal["unsettled_native_deltas"]
            and marker["checkpoint_count"] == 24
            and report["stable_inputs"]
            and report["state"] == "STOPPED"
            and report["authority"] is False
            and report["executions"] == len(io.trades) == 40
            and len(checks) == 5
            and all(checks.values())
        ):
            raise RuntimeError("private qualification outcome missing")


def check_checkpoint_clocks(samples):
    """Catch virtual-machine pauses invisible to both guest monotonic clocks."""
    first = samples[0]
    start = datetime.fromisoformat(first["started_at_utc"])
    for index, sample in enumerate(samples, 1):
        elapsed = 300 * index
        expected = start + timedelta(seconds=elapsed)
        end = datetime.fromisoformat(sample["window_end_at_utc"])
        observed = datetime.fromisoformat(sample["observed_at_utc"])
        if (
            not first["campaign_id"]
            or sample["campaign_id"] != first["campaign_id"]
            or sample["started_at_utc"] != first["started_at_utc"]
            or sample["elapsed_seconds"] != elapsed
            or any(t.utcoffset() != timedelta(0) for t in (start, end, observed))
            or end != expected
            or abs(observed - expected) > timedelta(seconds=2)
        ):
            raise ValueError(f"offline clock discontinuity at {elapsed} seconds")


def final_checkpoint(directory):
    checkpoint = directory / "readiness.checkpoint-07200.json"
    if not checkpoint.is_file():
        raise SystemExit(
            "INCOMPLETE: no two-hour checkpoint. See outcome.json for closeout evidence."
        )
    samples = [
        json.loads((directory / f"readiness.checkpoint-{i:05d}.json").read_bytes())
        for i in range(300, 7201, 300)
    ]
    check_checkpoint_clocks(samples)
    return samples[-1]


if __name__ == "__main__":
    with (
        patch(
            "socket.socket.connect", side_effect=RuntimeError("offline fixture only")
        ),
        patch(
            "socket.getaddrinfo",
            side_effect=RuntimeError("offline fixture only"),
        ),
    ):
        run(
            Path(sys.argv[1]),
            7200,
            operator_managed_power=sys.argv[2:] == ["--operator-managed-power"],
        )
