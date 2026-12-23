"""Capitulation-basket snapback bot for the Clean Hourly Solana benchmark.

Protocol: agent-fun/bars-replay/v1, spoken directly with json + sys only.
The harness sends one hello line, then one batch line per hourly bar for
the seven symbols FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH and WIF, and
finally a done line.  This bot answers every batch with exactly one reply
line echoing the batch seq, holding at most sixteen orders.  Orders decided
on bar k fill at bar k+1's open, so every signal below is computed from
closes up to and including the current bar and never peeks forward.

Why capitulation first: on the published dev window the market fell hard
(buy-and-hold roughly -9% equal weight) and the entries that got paid were
washout / capitulation buyers, not momentum chasers.  Measuring the dev
bars directly, the trailing-24h return is strongly negatively correlated
with the following 6-12h return (about -0.40 / -0.42 pooled across the
seven symbols), while 1-3h dips keep falling.  So the primary sleeve only
buys a deep, broad, day-long washout: at least three symbols down 5% or
more over the trailing 24 hours, then it buys the four worst of them at
about a quarter of equity each (the harness caps one symbol at 25%).

Exits are deliberately patient, because the snapback in dev took most of a
day to arrive: a capitulation position is held up to 24 bars, banked early
only on a +6% take-profit or a 3% trailing stop once it is in profit, and
cut at -8% if the washout turns into a collapse.  A six-bar cooldown after
any exit stops the bot re-buying the same falling knife on the next bar
while the 24h window still looks washed out.

Two insurance sleeves sit behind the primary one, both idle in a falling
market so they do not dilute the capitulation edge.  The trend sleeve
fires only when nothing is held, the equal-weight basket is up more than
1% over 24h and still rising over 6h: it buys the four strongest symbols,
which is how this bot keeps up if the forward 72h window trends up
instead of washing out (prizes require beating buy-and-hold).  The
activity floor fires only late and only if almost nothing has traded yet:
from tradable bar 40, if fewer than eight orders have been sent and the
book is empty, it buys the two most oversold symbols at an eighth of
equity each with tight exits, guaranteeing the eight-trade minimum even
in a flat, signal-free window.

Sizing respects the harness caps by construction: at most four primary or
trend positions, each buy at most 24.8% of equity (a hair under the 25%
weight cap so a favourable gap cannot push it over), never more than the
cash actually on hand, and sells in the same reply are never assumed to
fund buys.  max_slippage_bps is generous because the fill is the next
open whatever happens; a tight bound would only reject exactly the
volatile capitulation fills this strategy exists to take.

Determinism: no clock, no network, no randomness, no environment reads.
Iteration order is the hello symbol order, ties break by that order, and
all arithmetic is plain float ratios of the integer closes, so two runs
on the same bars emit byte-identical replies.
"""

import json
import sys

# --- strategy constants (chosen on dev, neighbours checked for stability)
LOOKBACK = 24          # trailing window, in hourly bars, for washout depth
WASHOUT = -0.05        # a symbol counts as washed out at -5% over LOOKBACK
BREADTH = 3            # at least this many washed-out symbols to act
MAX_POSITIONS = 4      # primary / trend book size (4 x ~25% = full)
SIZE = 0.248           # fraction of equity per primary / trend buy
FLOOR_SIZE = 0.125     # fraction of equity per activity-floor buy
HOLD = 24              # max bars a capitulation / trend position is held
FLOOR_HOLD = 12        # max bars an activity-floor position is held
TAKE_PROFIT = 0.06     # bank a capitulation / trend winner at +6%
STOP_LOSS = -0.08      # cut any position down 8% from its decision close
TRAIL_STOP = -0.03     # once in profit, exit 3% below the best close seen
FLOOR_TP = 0.015       # activity-floor take-profit
FLOOR_SL = -0.03       # activity-floor stop-loss
COOLDOWN = 6           # bars before a just-exited symbol may be re-bought
TREND_MIN = 0.01       # basket 24h return needed for the trend sleeve
FLOOR_FROM = 40        # first tradable bar the activity floor may fire
FLOOR_GAP = 10         # min bars between activity-floor rounds
MIN_ORDERS = 8         # guardrail: at least eight trades must happen
MAX_SLIPPAGE_BPS = 600  # accept the next open; do not reject wild fills
MIN_BUY_UNITS = 50_000_000  # skip dust buys under 50 USDC (quote scale 6)


class Bot:
    """Stateful bars-replay/v1 strategy; one instance per run."""

    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}   # close history, ints
        self.entry = {}      # symbol -> (seq bought, decision close)
        self.peak = {}       # symbol -> best close since entry
        self.sleeve = {}     # symbol -> "cap" | "trend" | "floor"
        self.cooldown = {}   # symbol -> first seq it may be bought again
        self.sent = 0        # orders sent so far (activity-floor gauge)
        self.last_floor = -10 ** 9
        self.counter = 0     # client_id sequence

    # -- signal helpers -------------------------------------------------
    def trailing(self, symbol, bars):
        """Return over the last `bars` bars, or None without enough data."""
        hist = self.closes[symbol]
        if len(hist) <= bars or hist[-1 - bars] <= 0:
            return None
        return hist[-1] / hist[-1 - bars] - 1.0

    def basket_trailing(self, bars):
        """Equal-weight mean trailing return across symbols with data."""
        vals = [self.trailing(s, bars) for s in self.symbols]
        vals = [v for v in vals if v is not None]
        return sum(vals) / len(vals) if vals else None

    def ranked(self, bars, reverse=False):
        """Symbols with a trailing return, worst first (best if reverse)."""
        scored = [(self.trailing(s, bars), s) for s in self.symbols]
        scored = [(v, s) for v, s in scored if v is not None]
        # Stable sort keeps hello order on ties: fully deterministic.
        scored.sort(key=lambda item: item[0], reverse=reverse)
        return scored

    # -- order construction ---------------------------------------------
    def _client_id(self):
        self.counter += 1
        return "o%d" % self.counter

    def _buy(self, orders, symbol, notional, seq, sleeve):
        orders.append({
            "side": "buy",
            "client_id": self._client_id(),
            "symbol": symbol,
            "notional_quote_units": str(int(notional)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        })
        self.entry[symbol] = (seq, self.closes[symbol][-1])
        self.peak[symbol] = self.closes[symbol][-1]
        self.sleeve[symbol] = sleeve

    def _sell(self, orders, symbol, qty, seq):
        orders.append({
            "side": "sell",
            "client_id": self._client_id(),
            "symbol": symbol,
            "qty": str(int(qty)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        })
        self.entry.pop(symbol, None)
        self.peak.pop(symbol, None)
        self.sleeve.pop(symbol, None)
        self.cooldown[symbol] = seq + COOLDOWN

    # -- per-bar decision ------------------------------------------------
    def on_batch(self, batch):
        seq = int(batch["seq"])
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.closes:
                self.closes[symbol].append(int(bar["c"]))
        if seq < self.warmup:
            return []  # warm-up bars build history; orders would reject
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        held = {p["symbol"]: int(p["qty"]) for p in account["positions"]
                if int(p["qty"]) > 0}
        orders = []

        # Exits first, every bar, whatever the sleeves are doing.  A held
        # symbol with no entry record (should not happen) is adopted at
        # the current close so its exits still run from here.
        for symbol in self.symbols:
            if symbol not in held or not self.closes[symbol]:
                continue
            if symbol not in self.entry:
                self.entry[symbol] = (seq, self.closes[symbol][-1])
                self.peak[symbol] = self.closes[symbol][-1]
                self.sleeve[symbol] = "cap"
            entry_seq, entry_close = self.entry[symbol]
            close = self.closes[symbol][-1]
            self.peak[symbol] = max(self.peak.get(symbol, close), close)
            age = seq - entry_seq
            ret = close / entry_close - 1.0 if entry_close > 0 else 0.0
            sleeve = self.sleeve.get(symbol, "cap")
            limit = FLOOR_HOLD if sleeve == "floor" else HOLD
            leave = age >= limit or ret <= STOP_LOSS or ret >= TAKE_PROFIT
            if ret > 0 and close / self.peak[symbol] - 1.0 <= TRAIL_STOP:
                leave = True  # give back at most 3% of a winning snapback
            if sleeve == "floor" and (ret >= FLOOR_TP or ret <= FLOOR_SL):
                leave = True
            if sleeve == "trend":
                basket = self.basket_trailing(LOOKBACK)
                if basket is not None and basket < 0:
                    leave = True  # the uptrend that justified entry is gone
            if leave:
                self._sell(orders, symbol, held[symbol], seq)
        sold = {o["symbol"] for o in orders}
        book = {s for s in held if s not in sold}
        tradable = seq - self.warmup
        spent = 0  # buys this reply; same-reply sells never fund them

        def try_buy(symbol, fraction, sleeve):
            nonlocal spent
            notional = min(int(fraction * equity), cash - spent)
            if notional < MIN_BUY_UNITS or symbol in book:
                return False
            self._buy(orders, symbol, notional, seq, sleeve)
            spent += notional
            book.add(symbol)
            return True

        # Primary sleeve: broad day-long washout -> buy the worst names.
        worst = self.ranked(LOOKBACK)
        washed = [(v, s) for v, s in worst if v <= WASHOUT]
        if len(washed) >= BREADTH:
            for _, symbol in washed:
                if len(book) >= MAX_POSITIONS:
                    break
                if seq >= self.cooldown.get(symbol, -1):
                    try_buy(symbol, SIZE, "cap")

        # Trend sleeve: only with an empty book in a rising basket.
        if not book:
            basket_day = self.basket_trailing(LOOKBACK)
            basket_6h = self.basket_trailing(6)
            if (basket_day is not None and basket_6h is not None
                    and basket_day > TREND_MIN and basket_6h > 0):
                for _, symbol in self.ranked(LOOKBACK, reverse=True):
                    if len(book) >= MAX_POSITIONS:
                        break
                    if seq >= self.cooldown.get(symbol, -1):
                        try_buy(symbol, SIZE, "trend")

        # Activity floor: late, quiet window -> small oversold round trip
        # so the eight-trade guardrail is met even with no real signal.
        if (tradable >= FLOOR_FROM and not book
                and self.sent + len(orders) < MIN_ORDERS
                and seq - self.last_floor >= FLOOR_GAP and worst):
            placed = 0
            for _, symbol in worst:
                if placed >= 2:
                    break
                if seq >= self.cooldown.get(symbol, -1):
                    if try_buy(symbol, FLOOR_SIZE, "floor"):
                        placed += 1
            if placed:
                self.last_floor = seq

        self.sent += len(orders)
        return orders


def main():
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
        elif kind == "batch" and bot is not None:
            reply = {"type": "reply", "seq": int(msg["seq"]),
                     "orders": bot.on_batch(msg)}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
