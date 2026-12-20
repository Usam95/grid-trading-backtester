"""Quote-only spot decisions v1. One instance per uninterrupted BTCEUR run."""

from dataclasses import dataclass
from decimal import Decimal as D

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


@dataclass(frozen=True)
class GridBudget:
    allocation: D = D(250)
    reserve: D = D(50)
    target: D = D(25)
    slots: int = 8
    active_buys: int = 3
    bootstrap: bool = False
    tick: D = STEP
    step: D = STEP
    minimum: D = D(5)
    fee: D = FEE

    def __post_init__(self):
        if not all(
            isinstance(v, D) and v.is_finite()
            for v in (
                self.allocation,
                self.reserve,
                self.target,
                self.tick,
                self.step,
                self.minimum,
                self.fee,
            )
        ):
            raise ValueError("finite decimal terms required")
        if not (
            0 <= self.reserve < self.allocation
            and 0 < self.minimum <= self.target
            and self.tick > 0
            and self.step > 0
            and 0 <= self.fee < 1
            and type(self.bootstrap) is bool
            and type(self.slots) is int
            and type(self.active_buys) is int
            and 1 <= self.active_buys <= self.slots <= 11
        ):
            raise ValueError("invalid grid budget")


class QuoteGrid:
    """Serial event consumer. Stop and reconcile on any rejected event."""

    def __init__(self, variant: str, budget: GridBudget = GridBudget()):
        if variant not in ("C", "D"):
            raise ValueError("unknown variant")
        self.variant = variant
        self.budget = budget
        self.quote = budget.allocation
        self.lot_cost: dict[int, D] = {}
        self.base = ZERO
        self.fees = ZERO
        self.orders: dict[str, Order] = {}
        self.partial: dict[str, D] = {}
        self.cancelling: set[str] = set()
        self.levels: list[D] = []
        self.history: list[tuple[D, D]] = []
        self.minute = -1
        self.serial = self.cycles = self.buys = 0
        self.cap = budget.slots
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
        if quote < self.budget.reserve or self.base + signed < 0:
            raise ValueError("reconcile balances")
        if buy:
            self.lot_cost[order.rung] = self.lot_cost.get(order.rung, ZERO) + delta * price
        else:
            self.lot_cost[order.rung] *= (order.qty - cumulative) / (order.qty - previous)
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
            del self.lot_cost[order.rung]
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
        b = self.budget
        seed = b.bootstrap and not self.serial
        if minute % 60 == 59:
            width = max(D(".005"), 2 * b.fee + D(".001"))
            if self.variant == "D":
                atr = sum((x[1] for x in self.history[-60:]), D(0)) / 60 / close
                width = max(2 * b.fee + D(".001"), 4 * atr)
                change = close / self.history[0][0] - 1
                self.cap = (
                    0
                    if change <= -2 * width
                    else (min(4, b.slots) if width >= D(".01") else b.slots)
                )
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
                    (close * (1 - (i - int(seed)) * width) // b.tick) * b.tick
                    for i in range(11, -1, -1)
                ]
                if self.levels[0] <= 0 or len(set(self.levels)) != 12:
                    self.levels = []
                    return
            excess = len(self.orders) - self.cap
            bids = sorted(
                (o for o in self.orders.values() if o.side == "BUY" and o.key not in self.partial),
                key=lambda o: o.price,
            )
            self.cancelling.update(o.key for o in bids[: max(0, excess)])
        if self.cancelling or not self.levels or len(self.orders) >= self.cap:
            return
        bids = [o for o in self.orders.values() if o.side == "BUY"]
        if len(bids) >= b.active_buys:
            return
        available = (
            self.quote
            - b.reserve
            - sum((o.qty - self.partial.get(o.key, ZERO)) * o.price * (1 + b.fee) for o in bids)
        )
        occupied = {o.rung for o in self.orders.values()}
        for i in range(10, -1, -1):
            price = self.levels[i]
            if price > close or (price == close and not seed) or i in occupied:
                continue
            remaining = b.slots - len(self.orders)
            principal = min(b.target, available / remaining / (1 + b.fee))
            qty = (principal // (price * b.step)) * b.step
            cost = price * qty
            if cost < b.minimum or cost * (1 + b.fee) > available:
                continue
            self._place("BUY", i, qty)
            available -= cost * (1 + b.fee)
            if (
                len(self.orders) >= self.cap
                or len(self.orders) - len(occupied) + len(bids) >= b.active_buys
            ):
                break
