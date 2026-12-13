"""Quote-only spot decisions v1. One instance per uninterrupted BTCEUR run."""

from dataclasses import dataclass
from decimal import Decimal as D, ROUND_DOWN

STEP = D("0.0001")
FEE = D("0.001")
ZERO = D(0)


@dataclass(frozen=True)
class Order:
    key: str
    side: str
    price: D
    qty: D
    rung: int


class QuoteGrid:
    """Serial event consumer. Stop and reconcile on any rejected event."""

    def __init__(self, variant: str):
        if variant not in ("C", "D"):
            raise ValueError("unknown variant")
        self.variant = variant
        self.quote = D(250)
        self.base = ZERO
        self.fees = ZERO
        self.orders: dict[str, Order] = {}
        self.partial: dict[str, D] = {}
        self.cancelling: set[str] = set()
        self.levels: list[D] = []
        self.history: list[tuple[D, D]] = []
        self.minute = -1
        self.serial = self.cycles = self.buys = 0
        self.cap = 8
        self.last = ZERO

    def _place(self, side, rung, qty):
        self.serial += 1
        key = f"q1{self.variant}-{self.serial}"
        self.orders[key] = Order(key, side, self.levels[rung + int(side == "SELL")], qty, rung)

    def fill(self, key: str, cumulative: D, price: D, fee: D):
        order = self.orders[key]
        previous = self.partial.get(key, ZERO)
        if not (previous < cumulative <= order.qty and price > 0 and fee >= 0):
            raise ValueError("invalid or duplicate fill")
        buy = order.side == "BUY"
        if (buy and price > order.price) or (not buy and price < order.price):
            raise ValueError("limit violated")
        delta = cumulative - previous
        signed = delta if buy else -delta
        quote = self.quote - signed * price - fee
        if quote < 50 or self.base + signed < 0:
            raise ValueError("reconcile balances")
        self.quote = quote
        self.base += signed
        self.fees += fee
        if cumulative < order.qty:
            self.partial[key] = cumulative
            return
        self.partial.pop(key, None)
        self.cancelling.discard(key)
        del self.orders[key]
        if buy:
            self.buys += 1
            self._place("SELL", order.rung, order.qty)
        else:
            self.cycles += 1

    def cancelled(self, key: str):
        if key not in self.cancelling or key in self.partial:
            raise ValueError("reconcile unexpected cancellation")
        self.cancelling.remove(key)
        del self.orders[key]

    def close(self, minute: int, high: D, low: D, close: D):
        if minute != self.minute + 1 or not ZERO < low <= close <= high:
            raise ValueError("invalid or missing closed minute")
        self.minute = minute
        tr = max(high, self.last or close) - min(low, self.last or close)
        self.last = close
        self.history.append((close, tr))
        if len(self.history) > 61:
            self.history.pop(0)
        if minute < 59:
            return
        if minute % 60 == 59:
            width = D(".005")
            if self.variant == "D":
                atr = sum(x[1] for x in self.history[-60:]) / 60 / close
                width = max(2 * FEE + D(".001"), 4 * atr)
                change = close / self.history[0][0] - 1
                self.cap = 0 if change <= -2 * width else (4 if width >= D(".01") else 8)
            # Never move an outstanding pair. Refresh only after all bids retire.
            if (
                not self.base
                and self.orders
                and self.cap
                and (close > self.levels[-1] + self.levels[-1] - self.levels[-2])
            ):
                self.cancelling.update(self.orders)
            if not self.base and not self.orders and self.cap:
                if width * 11 >= 1:
                    self.cap = 0
                    return
                self.levels = [
                    (close * (1 - i * width)).quantize(STEP, ROUND_DOWN) for i in range(11, -1, -1)
                ]
            excess = len(self.orders) - self.cap
            bids = sorted(
                (o for o in self.orders.values() if o.side == "BUY" and o.key not in self.partial),
                key=lambda o: o.price,
            )
            self.cancelling.update(o.key for o in bids[: max(0, excess)])
        if self.cancelling or not self.levels or len(self.orders) >= self.cap:
            return
        bids = [o for o in self.orders.values() if o.side == "BUY"]
        if len(bids) >= 3:
            return
        available = (
            self.quote
            - 50
            - sum((o.qty - self.partial.get(o.key, ZERO)) * o.price * (1 + FEE) for o in bids)
        )
        occupied = {o.rung for o in self.orders.values()}
        for i in range(10, -1, -1):
            price = self.levels[i]
            if price >= close or i in occupied:
                continue
            qty = (D(25) / price).quantize(STEP, ROUND_DOWN)
            cost = price * qty
            if cost < 5 or cost * (1 + FEE) > available:
                continue
            self._place("BUY", i, qty)
            available -= cost * (1 + FEE)
            if len(self.orders) >= self.cap or len(self.orders) - len(occupied) + len(bids) >= 3:
                break
