"""Read the pinned test6 artifact in read-only mode. No Studio mutations."""

import gzip
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

from gridlab.canonical.quote_grid import GridBudget, QuoteGrid
from gridlab.canonical.events import DomainTime
from gridlab.runtime.market_data import MarketKline
from gridlab.runtime.testnet import parse_execution_report
from gridlab.runtime.testnet_quote_grid import QuoteGridSession


def candles(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    artifact = "research-artifact:a15c7b44fa62dabc92a49b834d6cd952c8636a2f4902154228f60da051acca24"
    start = datetime(2025, 2, 1, tzinfo=timezone.utc)
    count = 0
    for blob, pd, cd, di, ri in db.execute(
        """
        select m.payload_blob,m.payload_digest,m.content_digest,m.dataset_identity,m.range_identity
        from studio_research_shared_market_bar_chunks m
        join studio_research_trial_artifact_shared_chunks c on m.content_key=c.market_content_key
        where c.artifact_id=? order by c.chunk_index""",
        (artifact,),
    ):
        raw = gzip.decompress(blob)
        if (
            hashlib.sha256(blob).hexdigest() != pd
            or hashlib.sha256(raw).hexdigest() != cd
            or di != "d26ee072d9940eed1cc114f3b8377e036117771589a6df0f42eb124eda389272"
            or ri != "60dfc9ddb9f90fb5f1bf4a02212aa8151fe514fb7df7931351e1ba5cab83b766"
        ):
            raise ValueError("artifact mismatch")
        for r in json.loads(raw, parse_float=D):
            if r["bar_index"] != count or datetime.fromisoformat(
                r["timestamp"].replace("Z", "+00:00")
            ) != start + timedelta(minutes=count):
                raise ValueError("noncontinuous test6")
            time = DomainTime(start + timedelta(minutes=count + 1))
            ms = int(start.timestamp()) * 1000 + count * 60000
            yield (
                count,
                MarketKline(
                    "market-kline/v1",
                    f"binance-spot:BTCEUR:kline:1m:{ms}",
                    ms,
                    "BTCEUR",
                    "1m",
                    ms,
                    ms + 59999,
                    time,
                    time,
                    *(str(r[k]) for k in ("open", "high", "low", "close", "volume")),
                ),
            )
            count += 1
    db.close()
    if count != 525600:
        raise ValueError("incomplete test6")


class Replay:
    def __init__(self, variant, budget=GridBudget()):
        self.grid = QuoteGrid(variant, budget)
        self.peak = budget.allocation
        self.drawdown = D(0)

    def bar(self, i, bar):
        if i == 0:
            self.session = QuoteGridSession(
                self.grid.variant, bar.open_time_ms, self.grid.budget
            )
        opening, high, low, close = map(D, (bar.open, bar.high, bar.low, bar.close))
        g = self.grid

        def report(key, qty=D(0), price=None):
            event = parse_execution_report(
                dict(
                    e="executionReport",
                    s="BTCEUR",
                    c=key,
                    i=key,
                    x="TRADE" if qty else "CANCELED",
                    X="FILLED" if qty else "CANCELED",
                    l=str(qty),
                    z=str(qty),
                    N="EUR",
                    n=format(qty * (price or 0) * g.budget.fee, "f"),
                    E=bar.close_time_ms,
                    t=i,
                )
            )
            self.session.report(event, last_price=price)

        # Snapshot at open. New intents cannot fill on the triggering candle.
        for o in tuple(g.orders.values()):
            if o.side == "BUY" and low <= o.price:
                price = min(opening, o.price)
            elif o.side == "SELL" and high >= o.price:
                price = max(opening, o.price)
            else:
                continue
            g.fill(o.key, o.qty, price, price * o.qty * g.budget.fee)
            report(o.key, o.qty, price)
        g.close(i, high, low, close)
        self.session.candle(bar)
        if vars(g) != vars(self.session.grid):
            raise ValueError(f"decision mismatch at {i}")
        for key in sorted(g.cancelling):
            g.cancelled(key)
            report(key)
        equity = g.quote + g.base * close
        self.peak = max(equity, self.peak)
        self.drawdown = max(self.drawdown, 1 - equity / self.peak)


if __name__ == "__main__":
    runs = [
        Replay(v, GridBudget(bootstrap=seed)) for seed in (False, True) for v in "CD"
    ]
    for bar in candles(sys.argv[1]):
        for run in runs:
            run.bar(*bar)
    for run in runs:
        g = run.grid
        equity = g.quote + g.base * g.last
        print(
            g.variant,
            g.budget.bootstrap,
            equity,
            (equity / g.budget.allocation - 1) * 100,
            run.drawdown * 100,
            g.buys,
            g.cycles,
            g.fees,
            g.base,
            g.quote,
            g.last,
            sum(g.lot_cost.values()) / g.base if g.base else None,
        )
