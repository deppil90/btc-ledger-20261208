# BTC Ledger bot: deterministic EMA-crossover trader (python3.13, standard library only).
#
# Protocol (agent-fun/btc-ledger/v1): one JSON candle line on stdin per asset per 15-minute
# step, in the order ETH, SOL, RAY; exactly one JSON decision line on stdout per input line,
# flushed before the next line is read; stdin ends after the last line, then exit.
#   In:  {"asset":"ETH","t":<close ms>,"open":"...","high":"...","low":"...","close":"...","volume":"0"}
#        Prices are decimal integer strings in pBTC (10^-12 BTC) per whole unit; volume is "0".
#   Out: {"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}, N an integer 20..100.
#
# Strategy (see STRATEGY.md for the full write-up): per asset, a fast EMA (6 candles) over a
# slow EMA (24 candles) of the close, all in exact integer fixed-point arithmetic. It buys 30% of
# total holdings once an uptrend is confirmed (fast EMA at least 0.3% above the slow one, one
# entry per trend leg), and sells everything when the fast EMA crosses back below, or on a 3%
# stop-loss / 4% trailing stop / 12% take-profit from the fill price. The bot replays the
# ledger's own rules internally (fills at the next candle's open, 0.3% fee, exact integer
# amounts) so it always knows its BTC balance, its positions and its total holdings, and never
# issues an order the replay would reject for insufficient BTC.
#
# Determinism: pure integer arithmetic, no floats, no randomness, no clock, no network, no
# dict-order dependence (assets are handled in the fixed universe order). Two runs on the same
# candles produce byte-identical decision logs.
#
# The grader runs `python3 -P -s /bot/main.py` with this directory mounted at /bot.

import json
import sys

STEP_MS = 15 * 60_000
SCALE = 1_000_000  # fixed-point scale for the EMAs (prices are integers, so this is exact)
FAST_SPAN = 6      # fast EMA span, in candles (1.5 h)
SLOW_SPAN = 24     # slow EMA span, in candles (6 h)
WARMUP = 24        # candles of history per asset before the first trade
BUY_PCT = 30       # percent of total holdings spent per entry
SELL_PCT = 100     # exits always close the whole position
CROSS_MIN_BPS = 30     # fast EMA must sit at least 0.30% above the slow one to buy
STOP_LOSS_BPS = 300    # sell when the close is 3% below the fill price
TRAILING_BPS = 400     # sell when the close is 4% below the peak close since entry
TAKE_PROFIT_BPS = 1200  # sell when the close is 12% above the fill price
LATE_LINE = 840    # stop opening new positions after this input line (step 280 of 288)
HOLD = {"action": "hold"}
UNIVERSE = ("ETH", "SOL", "RAY")


def _ema_update(ema, price, span):
    """One EMA step in exact integer fixed-point: ema += (price - ema) * 2 / (span + 1)."""
    return ema + (price * SCALE - ema) * 2 // (span + 1)


class AssetState:
    __slots__ = ("count", "fast", "slow", "prev_fast", "prev_slow", "held",
                 "pending", "qty", "entry_open", "peak_close", "latest_close",
                 "armed")

    def __init__(self):
        self.count = 0
        self.fast = 0
        self.slow = 0
        self.prev_fast = 0
        self.prev_slow = 0
        self.held = False       # a filled position is open
        self.pending = None     # (side, amount, t) of an order waiting to fill, else None
        self.qty = 0            # position size, in 10^-12 units
        self.entry_open = 0     # open price the entry filled at (pBTC per whole unit)
        self.peak_close = 0     # highest close seen while holding (pBTC per whole unit)
        self.latest_close = 0   # latest close seen (pBTC per whole unit)
        self.armed = True       # may open a new position; cleared on entry/exit, re-armed
                                # only once the fast EMA has dipped back below the slow one,
                                # so each trend leg gets exactly one entry


class Bot:
    def __init__(self):
        self.balance = 10 ** 12          # BTC balance, pBTC; starts at 1 BTC
        self.assets = {a: AssetState() for a in UNIVERSE}
        self.line_no = 0

    def equity(self):
        """Total holdings E: BTC balance plus every position at its latest close, no fee."""
        e = self.balance
        for a in UNIVERSE:
            st = self.assets[a]
            if st.qty:
                e += st.qty * st.latest_close // 10 ** 12
        return e

    def waiting_buys(self):
        """BTC already committed to buy orders still waiting to fill."""
        return sum(st.pending[1] for st in self.assets.values()
                   if st.pending is not None and st.pending[0] == "buy")

    def settle_pending(self, st, open_, t):
        """Resolve this asset's pending order: it filled at this candle's open when this is
        the very next step after the decision, else the replay rejected it (no candle)."""
        side, amount, decided_t = st.pending
        st.pending = None
        if t != decided_t + STEP_MS:
            return  # rejected (no_candle): nothing changed
        if side == "buy":
            qty = amount * 9970 // 10000 * 10 ** 12 // open_
            if qty == 0:
                return  # rejected (zero_qty): takes no BTC
            self.balance -= amount
            st.qty += qty
            st.held = True
            st.entry_open = open_
            st.peak_close = 0
        else:  # sell
            gross = amount * open_ // 10 ** 12
            self.balance += gross * 9970 // 10000
            st.qty -= amount
            if st.qty == 0:
                st.held = False
                st.entry_open = 0
                st.peak_close = 0

    def decide(self, line):
        """The decision for one candle line. A line that cannot be read is answered hold."""
        self.line_no += 1
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t = c.get("asset"), c.get("t")
        open_, close = c.get("open"), c.get("close")
        if asset not in self.assets or type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
                and isinstance(close, str) and close.isascii() and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        o, k = int(open_), int(close)
        if o <= 0 or k <= 0:
            return HOLD

        st = self.assets[asset]
        if st.pending is not None:
            self.settle_pending(st, o, t)
        st.latest_close = k
        if st.held and k > st.peak_close:
            st.peak_close = k

        # EMA update (seeded on the first close seen).
        st.prev_fast, st.prev_slow = st.fast, st.slow
        if st.count == 0:
            st.fast = k * SCALE
            st.slow = k * SCALE
        else:
            st.fast = _ema_update(st.fast, k, FAST_SPAN)
            st.slow = _ema_update(st.slow, k, SLOW_SPAN)
        st.count += 1

        if st.pending is not None or st.count < WARMUP:
            return HOLD

        cross_down = st.prev_fast >= st.prev_slow and st.fast < st.slow
        strong_up = st.fast * 10000 >= st.slow * (10000 + CROSS_MIN_BPS)
        in_trend = st.fast > st.slow
        if not in_trend:
            st.armed = True  # trend turned down: the next up leg may be entered

        if st.held:
            stop = k * 10000 <= st.entry_open * (10000 - STOP_LOSS_BPS)
            trail = st.peak_close and k * 10000 <= st.peak_close * (10000 - TRAILING_BPS)
            profit = k * 10000 >= st.entry_open * (10000 + TAKE_PROFIT_BPS)
            if cross_down or stop or trail or profit:
                st.armed = False
                st.pending = ("sell", st.qty, t)
                return {"action": "sell", "pct": SELL_PCT}
            return HOLD

        if self.line_no > LATE_LINE:
            return HOLD
        # Level entry, not an edge trigger: the crossing candle itself sits only a hair
        # above the slow EMA, so a strength filter on the edge alone never fires. One
        # entry per trend leg (armed), once the uptrend is confirmed 0.3% above the slow EMA.
        if st.armed and in_trend and strong_up:
            e = self.equity()
            want = e * BUY_PCT // 100
            if want > self.balance - self.waiting_buys():
                return HOLD  # never issue a buy the replay would reject for insufficient BTC
            st.armed = False
            st.pending = ("buy", want, t)
            return {"action": "buy", "pct": BUY_PCT}
        return HOLD


def main():
    """Answer every line on stdin with one decision line on stdout, flushed at once, until
    end of input."""
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
