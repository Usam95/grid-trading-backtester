"""Decision-only Testnet session. Never dispatch or infer fills from public data."""

from decimal import Decimal
from gridlab.canonical.quote_grid import GridBudget, QuoteGrid
from gridlab.runtime.market_data import MarketKline
from gridlab.runtime.testnet import TestnetExecutionReport


class QuoteGridSession:
    def __init__(
        self,
        variant: str,
        first_open_ms: int,
        budget: GridBudget = GridBudget(),
        *,
        symbol="BTCEUR",
        quote_asset="EUR",
    ):
        if not quote_asset or not symbol.endswith(quote_asset) or symbol == quote_asset:
            raise ValueError("invalid market")
        self.symbol = symbol
        self.quote_asset = quote_asset
        self.grid = QuoteGrid(variant, budget)
        self.start = first_open_ms

    def candle(self, bar: MarketKline):
        if (
            bar.symbol != self.symbol
            or bar.open_time_ms != self.start + (self.grid.minute + 1) * 60000
        ):
            raise ValueError("unexpected market or discontinuity")
        self.grid.close(
            self.grid.minute + 1, Decimal(bar.high), Decimal(bar.low), Decimal(bar.close)
        )

    def report(self, event: TestnetExecutionReport, *, last_price: Decimal | None = None):
        key = event.client_order_id
        g = self.grid
        if event.symbol != self.symbol or key not in g.orders:
            raise ValueError("unbound report")
        cumulative = event.cumulative_filled_quantity.decimal
        if event.execution_type == event.order_status == "CANCELED" and cumulative == 0:
            g.cancelled(key)
            return
        if event.execution_type == event.order_status == "NEW" and cumulative == 0:
            return
        if (
            event.execution_type != "TRADE"
            or last_price is None
            or event.commission_asset != self.quote_asset
            or event.commission.kind != "quote_quantity"
            or event.order_status
            != ("FILLED" if cumulative == g.orders[key].qty else "PARTIALLY_FILLED")
            or cumulative - g.partial.get(key, 0) != event.last_filled_quantity.decimal
        ):
            raise ValueError("unreconciled execution")
        g.fill(key, cumulative, last_price, event.commission.decimal)
