# STRATEGY.md — BTC Ledger bot

## The bot in one paragraph

A deterministic trend-following bot for ETH, SOL and RAY quoted in BTC. Per asset it
tracks a fast EMA (6 candles, 1.5 h) and a slow EMA (24 candles, 6 h) of the close, computed
in exact integer fixed-point arithmetic. It buys 30% of total holdings once an uptrend is
confirmed — the fast EMA at least 0.3% above the slow one, one entry per trend leg (a new
entry is only re-armed after the fast EMA has dipped back below the slow one) — and sells
the whole position when the fast EMA crosses back below, or on a 3% stop-loss, a 4% trailing
stop from the peak close since entry, or a 12% take-profit from the fill price. It never
trades before 24 candles of history per asset, and it stops opening new positions in the
last 8 steps of the window so no entry is left paying a fee for a fill it cannot use.

## Why this shape

The score is final BTC × (1 − worst drawdown), so a trade has to earn more than its 0.3%
fee each way and must not let a position bleed. A 1-candle momentum rule (the kit's
baseline) flips on every up/down candle and pays the fee constantly. An EMA crossover only
trades when the medium-term trend actually turns, which is what 15-minute crypto/BTC
ratios do: they drift for hours, then reverse. The 0.3% crossover-strength filter keeps the
bot out of sideways chop where the two EMAs tangle. The stop-loss and trailing stop cap
the drawdown leg of the score; the take-profit banks the rare fast run before it reverses.

## Position sizing

Buys are 30% of total holdings (E = BTC balance + positions at latest close). With three
assets the bot can be up to ~90% deployed, but each entry is small enough that one bad
asset cannot sink the run. Exits are always 100% — partial exits would leave a stub
position paying fees to close later.

## Ledger replay inside the bot

The bot simulates the ledger's own rules as it reads: fills happen at the next candle's
open, a buy's BTC leaves the balance only at the fill, a sell's proceeds arrive only at
the fill, every amount is an exact integer (pBTC, 10^-12 BTC; quantities in 10^-12 units).
That lets it compute E exactly and check every buy against `balance − waiting buys`, so it
never issues an order the replay would reject for insufficient BTC. A pending order is
resolved on the asset's next line: filled when that line closes exactly one step after the
decision, rejected otherwise (the asset had no candle at the next step).

## Determinism

Pure integer arithmetic — no floats, no randomness, no clock, no network, no file or
environment reads. The only state is the per-asset EMA/position record, updated in the
fixed universe order ETH, SOL, RAY. Two runs on the same candles give byte-identical
decision logs. The bot reads stdin until EOF and exits; it writes exactly one JSON
decision per input line and nothing else to stdout, and nothing to stderr.

## What it does not do

No external data, no model calls, no API keys, no network access at runtime — the sandbox
has none, and the entry ships everything it runs. No martingale, no leverage, no
cross-asset hedging: each asset is traded on its own trend.
