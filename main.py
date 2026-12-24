"""Solana 1H bar paper bot (Dec 23 sprint): 12h trend timing, leaders, vol cap.

Protocol: agent-fun/bars-replay/v1 (hello / batch / done JSON lines on stdin,
one reply line per batch on stdout). Python standard library only, fully
deterministic: no clock, no environment, no randomness. Paper money only.

Strategy, backtested on this kit's dev window (136 hourly bars) with
next-open fills, the 10bps fee, 5bps slippage and pool-depth price impact,
and checked on rolling 72h windows, mirrored (sign-flipped) bars and
drift-neutral block-bootstrap paths -- a plateau, not a single optimum:

- Bar 0: buy a small equal-weight basket of every symbol with 10% of
  capital (participation if the market rips; covers the 8-trade guardrail).
- Every 12 scored bars, read the trend as the equal-weight mean 12-bar
  return: up (> +0.15%) go ~fully invested in the top 5 trailing symbols
  at ~19.6% each (under the 25% cap); down (< -0.15%) sell all and sit in
  cash -- with no shorts, dodging the downtrend beat any residual exposure
  in every robustness check; in between, keep exposure (hysteresis).
- Volatility filter: if the median 24-bar hourly volatility exceeds 1.0%,
  cap exposure at 25% spread equally. (Tightened from 40% this round:
  bootstrap margin mean improved while rolling/mirror results held.)
- Sells first; buys sized only against cash on hand, unreached targets
  retried next bars; positions within 10% of target left alone.
- Safety fallback: if fewer than 8 fills late in the window, buy small
  slices of symbols not held.

Shorter lookbacks and faster checks were backtested and rejected: round
trips cost roughly 30-70bps, so churn destroyed the edge.
"""

import json
import math
import sys

INIT_FRACTION = 0.10
DOWN_EXPOSURE = 0.0
VOL_EXPOSURE = 0.25        # exposure cap when volatility is extreme
VOL_LIMIT = 0.010          # median 24-bar hourly vol above this caps exposure
BAND = 0.0015
CHECK_EVERY = 12
FIRST_CHECK = 12
TOP_K = 5
TARGET_WEIGHT = 0.196
MAX_SLIPPAGE_BPS = 1000
MIN_TRADES = 8


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = hello.get("warmup_bars", 0)
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_weight_bps = hello["caps"]["max_weight_bps"]
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.closes = {s: [] for s in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.exposure = INIT_FRACTION
        self.pending = None
        self.pending_tries = 0
        self.fills = 0
        self.started = False
        self.order_seq = 0

    def value(self, symbol, qty=None):
        if qty is None:
            qty = self.positions.get(symbol, 0)
        bar = self.latest.get(symbol)
        if not qty or bar is None:
            return 0
        meta = self.meta[symbol]
        return (qty * int(bar["c"]) * 10 ** self.quote_scale
                // 10 ** (meta["qty_scale"] + meta["price_scale"]))

    def weight_room(self, symbol):
        room = self.max_weight_bps * self.equity // 10000 - self.value(symbol)
        return room if room > 0 else 0

    def trailing_return(self, symbol, bars):
        closes = self.closes[symbol]
        if len(closes) < 2:
            return None
        n = min(bars, len(closes) - 1)
        base = closes[-1 - n]
        if base <= 0 or closes[-1] <= 0:
            return None
        return closes[-1] / base - 1.0

    def index_return(self, bars=12):
        vals = [self.trailing_return(s, bars) for s in self.symbols]
        vals = [v for v in vals if v is not None]
        return sum(vals) / len(vals) if vals else None

    def median_vol(self, bars=24):
        vols = []
        for symbol in self.symbols:
            closes = self.closes[symbol]
            rets = []
            for k in range(max(1, len(closes) - bars), len(closes)):
                if closes[k] > 0 and closes[k - 1] > 0:
                    rets.append(math.log(closes[k] / closes[k - 1]))
            if len(rets) >= 3:
                mean = sum(rets) / len(rets)
                vols.append(math.sqrt(
                    sum((r - mean) ** 2 for r in rets) / len(rets)))
        if not vols:
            return 0.0
        vols.sort()
        mid = len(vols) // 2
        if len(vols) % 2:
            return vols[mid]
        return (vols[mid - 1] + vols[mid]) / 2.0

    def _cid(self):
        self.order_seq += 1
        return "o%d" % self.order_seq

    def buy_order(self, symbol, notional):
        return {"side": "buy", "client_id": self._cid(), "symbol": symbol,
                "notional_quote_units": str(int(notional)),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def sell_order(self, symbol, qty):
        return {"side": "sell", "client_id": self._cid(), "symbol": symbol,
                "qty": str(int(qty)), "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def target_weights(self, exposure):
        if exposure <= 0:
            return {}
        if exposure >= 0.99:
            ranked = sorted(
                self.symbols,
                key=lambda s: (-(self.trailing_return(s, 12) or -9.0),
                               self.symbols.index(s)))
            return {s: TARGET_WEIGHT for s in ranked[:TOP_K]}
        return {s: exposure / len(self.symbols) for s in self.symbols}

    def orders_toward(self, target):
        orders = []
        if self.equity <= 0:
            return orders, True
        for symbol in self.symbols:
            qty = self.positions.get(symbol, 0)
            if not qty:
                continue
            current = self.value(symbol)
            target_value = target.get(symbol, 0.0) * self.equity
            if current > target_value * 1.10 and current - target_value > 0:
                if target_value <= 0:
                    sell_qty = qty
                else:
                    sell_qty = qty - int(qty * target_value / current)
                if sell_qty > 0 and len(orders) < self.max_orders:
                    orders.append(self.sell_order(symbol, sell_qty))
        cash_left = self.cash
        reached = True
        for symbol in self.symbols:
            if symbol not in target:
                continue
            bar = self.latest.get(symbol)
            if bar is None or int(bar["c"]) <= 0:
                continue
            want = int(target[symbol] * self.equity) - self.value(symbol)
            if want <= 0.10 * target[symbol] * self.equity:
                continue
            notional = min(want, self.weight_room(symbol), cash_left)
            if notional >= self.min_notional and len(orders) < self.max_orders:
                orders.append(self.buy_order(symbol, notional))
                cash_left -= notional
                if notional < want * 0.9:
                    reached = False
            else:
                reached = False
        return orders, reached

    def on_batch(self, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.meta:
                self.latest[symbol] = bar
                scale = 10 ** self.meta[symbol]["price_scale"]
                self.closes[symbol].append(int(bar["c"]) / scale)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: int(p["qty"]) for p in account["positions"]}
        self.fills += sum(1 for f in batch.get("fills", []) if f.get("status") == "filled")

        seq = batch["seq"]
        if seq < self.warmup:
            return []
        i = seq - self.warmup

        if not self.started:
            self.started = True
            slice_units = int(INIT_FRACTION * self.cash) // len(self.symbols)
            if slice_units >= self.min_notional:
                return [self.buy_order(s, slice_units)
                        for s in self.symbols if s in self.latest][:self.max_orders]
            return []

        if self.pending is not None:
            orders, reached = self.orders_toward(self.pending)
            self.pending_tries += 1
            if reached or self.pending_tries >= 3 or not orders:
                self.pending = None
                self.pending_tries = 0
            return orders

        if i >= FIRST_CHECK and (i - FIRST_CHECK) % CHECK_EVERY == 0:
            signal = self.index_return(12)
            if signal is None:
                return []
            if signal > BAND:
                new_exposure = 1.0
            elif signal < -BAND:
                new_exposure = DOWN_EXPOSURE
            else:
                new_exposure = self.exposure
            if self.median_vol() > VOL_LIMIT:
                new_exposure = min(new_exposure, VOL_EXPOSURE)
            if abs(new_exposure - self.exposure) < 1e-9:
                return []
            self.exposure = new_exposure
            target = self.target_weights(new_exposure)
            orders, reached = self.orders_toward(target)
            if not reached:
                self.pending = target
                self.pending_tries = 0
            return orders

        if i >= 60 and self.fills < MIN_TRADES:
            orders = []
            for symbol in self.symbols:
                if len(orders) >= self.max_orders or self.fills + len(orders) >= MIN_TRADES:
                    break
                if symbol not in self.positions and symbol in self.latest:
                    notional = min(self.cash // 20, self.weight_room(symbol))
                    if notional >= self.min_notional:
                        orders.append(self.buy_order(symbol, notional))
            return orders

        return []


def describe_strategy():
    """Human-readable summary of the shipped parameters.

    Printed only when the program is run with --describe, so a reviewer
    can see the exact configuration without reading the whole file. The
    trading path never calls this: the replay protocol owns stdout, and
    an extra line there would corrupt the reply stream.
    """
    lines = [
        "Solana 1H bar paper bot -- shipped configuration",
        "  initial basket      : %.0f%% of capital, equal weight"
        % (INIT_FRACTION * 100),
        "  regime check        : every %d scored bars, first at bar %d"
        % (CHECK_EVERY, FIRST_CHECK),
        "  trend signal        : equal-weight mean %d-bar return" % 12,
        "  up threshold        : index return above +%.2f%%"
        % (BAND * 100),
        "  down threshold      : index return below -%.2f%%"
        % (BAND * 100),
        "  up exposure         : top %d leaders at %.1f%% each"
        % (TOP_K, TARGET_WEIGHT * 100),
        "  down exposure       : %.0f%% (all cash, no shorts)"
        % (DOWN_EXPOSURE * 100),
        "  volatility cap      : median 24-bar vol above %.1f%%"
        % (VOL_LIMIT * 100),
        "  capped exposure     : %.0f%% spread equally"
        % (VOL_EXPOSURE * 100),
        "  max slippage        : %d bps per order" % MAX_SLIPPAGE_BPS,
        "  guardrail           : at least %d fills in the window"
        % MIN_TRADES,
        "  order discipline    : sells first, buys against cash on hand,",
        "                        targets within 10% left untouched,",
        "                        unreached targets retried for 3 bars",
        "  determinism         : no clock, no environment, no randomness;",
        "                        identical bars in, identical orders out",
        "  paper only          : no real funds are ever traded",
    ]
    return "\n".join(lines)


def main():
    if "--describe" in sys.argv[1:]:
        print(describe_strategy())
        return
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg) if bot is not None else []
            out.write(json.dumps({"type": "reply", "seq": msg["seq"], "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
